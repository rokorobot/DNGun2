from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import yaml

# ---------------------------------------------------------------------------
# Opportunity Radar engine (MVP 2.0). Pure functions plus one network call
# (fetch_news, which tries each news source). Rules live in rules/radar.yaml.
#
#   domain -> watch profile (keywords + markets) -> news queries
#   headline x profile -> match score with explanation lines
#
# News sources, tried in the order of `news_sources` in radar.yaml:
#   gdelt    GDELT DOC 2.0 API: free and open, commercial use allowed, one
#            request per 5 seconds. Often answers 429 even below that.
#   newsdata NewsData.io: needs NEWSDATA_API_KEY. Terms allow internal
#            business use with attribution ("Powered by NewsData.io API").
#            Free plan: 200 requests/day, 10 articles each, 100-character
#            queries, last 48 hours only, 12-hour delay.
# Google News RSS is NOT used: its terms limit the feed to personal,
# non-commercial use.
# ---------------------------------------------------------------------------

RULES_PATH = Path(__file__).resolve().parent / "rules" / "radar.yaml"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
NEWSDATA_URL = "https://newsdata.io/api/2/news"
NEWSDATA_KEY_ENV = "NEWSDATA_API_KEY"
GDELT_MIN_INTERVAL_SECONDS = 5.5
GDELT_RETRY_BACKOFF_SECONDS = (15, 30)  # waits before retrying a rate-limited request
GENERIC_TLD_MARKET = "GLOBAL"
MIN_KEYWORD_LENGTH = 3  # GDELT rejects shorter search terms

_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


@lru_cache(maxsize=1)
def load_radar_rules(path: Path = RULES_PATH) -> dict:
    with path.open(encoding="utf-8") as handle:
        rules = yaml.safe_load(handle)
    for section in ("tld_markets", "markets", "regions", "event_terms", "events", "scoring", "vocabulary"):
        if section not in rules:
            raise ValueError(f"radar.yaml is missing section '{section}'")
    for event in rules["events"]:
        event["regex"] = re.compile(event["pattern"], re.IGNORECASE)
    rules["vocabulary"] = {
        str(word).lower() for word in rules["vocabulary"] + rules.get("vocabulary_extra", [])
    }
    return rules


# --- Portfolio parsing ------------------------------------------------------


def normalize_domain(raw: str) -> str | None:
    value = raw.strip().lower()
    value = re.sub(r"^[a-z]+://", "", value)
    value = value.split("/")[0].split("?")[0].strip(".")
    if value.startswith("www."):
        value = value[4:]
    return value if _DOMAIN_RE.match(value) else None


def _split_multi(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in re.split(r"[|/;,]", value) if part.strip()]


def parse_portfolio(text: str) -> tuple[list[dict], list[str]]:
    """Parse a pasted list or CSV (comma or semicolon). Returns (rows, invalid)."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return [], []
    first = lines[0].lower()
    delimiter = ";" if first.count(";") > first.count(",") else ","
    has_header = "domain" in first
    rows: list[dict] = []
    invalid: list[str] = []
    seen: set[str] = set()
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    header = [h.strip().lower() for h in next(reader)] if has_header else ["domain"]
    for record in reader:
        if not record or not record[0].strip():
            continue
        cells = dict(zip(header, record)) if has_header else {"domain": record[0]}
        domain = normalize_domain(cells.get("domain", ""))
        if domain is None:
            invalid.append(cells.get("domain", "").strip() or ",".join(record))
            continue
        if domain in seen:
            continue
        seen.add(domain)
        price_raw = (cells.get("price") or "").strip().replace(" ", "")
        price_raw = re.sub(r"[^0-9.,]", "", price_raw).replace(",", "")
        rows.append(
            {
                "domain": domain,
                "price": float(price_raw) if price_raw else None,
                "markets": _split_multi(cells.get("markets")),
                "keywords": _split_multi(cells.get("keywords")),
                "industry": (cells.get("industry") or "").strip() or None,
                "notes": (cells.get("notes") or "").strip() or None,
            }
        )
    return rows, invalid


# --- Watch profiles ---------------------------------------------------------


def split_tld(domain: str, rules: dict | None = None) -> tuple[str, str]:
    rules = rules or load_radar_rules()
    for tld in sorted(rules["tld_markets"], key=len, reverse=True):
        if domain.endswith("." + tld):
            return domain[: -len(tld) - 1], tld
    stem, _, tld = domain.rpartition(".")
    return stem, tld


def segment_words(stem: str, vocabulary: set[str]) -> list[str]:
    """Split a joined name into vocabulary words; unknown runs stay whole."""
    stem = stem.lower()
    n = len(stem)
    # best[i] = (unknown_chars, word_count, parts) for stem[:i]; fewer unknowns win.
    best: list[tuple[int, int, list[str]] | None] = [None] * (n + 1)
    best[0] = (0, 0, [])
    for i in range(n):
        if best[i] is None:
            continue
        unknown, count, parts = best[i]
        for j in range(i + 1, n + 1):
            piece = stem[i:j]
            known = piece in vocabulary
            candidate = (unknown + (0 if known else len(piece)), count + 1, parts + [piece])
            if best[j] is None or candidate[:2] < best[j][:2]:
                best[j] = candidate
    return best[n][2] if best[n] else [stem]


def build_watch_profile(
    domain: str,
    *,
    keywords: list[str] | None = None,
    markets: list[str] | None = None,
    industry: str | None = None,
    rules: dict | None = None,
) -> dict:
    """Keywords and markets for one domain; explicit values override the guess."""
    rules = rules or load_radar_rules()
    stem, tld = split_tld(domain.lower(), rules)
    if keywords:
        final_keywords = [k.lower() for k in keywords]
    else:
        parts = [p for chunk in re.split(r"[-.]", stem) for p in segment_words(chunk, rules["vocabulary"])]
        joined = stem.replace("-", "").replace(".", "")
        weak = set(rules.get("weak_words", []))
        final_keywords = [joined] + [p for p in parts if p != joined and p not in weak]
    if industry:
        final_keywords.append(industry.lower())
    final_keywords = list(dict.fromkeys(k for k in final_keywords if len(k) >= MIN_KEYWORD_LENGTH))
    return {
        "keywords": final_keywords or [stem],
        "markets": resolve_markets(markets, tld, rules),
        "industry": industry,
        "origin": "MANUAL" if (keywords or markets or industry) else "AUTO",
    }


def resolve_markets(markets: list[str] | None, tld: str, rules: dict | None = None) -> list[str]:
    rules = rules or load_radar_rules()
    if not markets:
        return [rules["tld_markets"].get(tld, GENERIC_TLD_MARKET)]
    resolved: list[str] = []
    for market in markets:
        code = market.strip().upper()
        if code in ("GLOBAL", "WORLD", "ALL"):
            resolved.append(GENERIC_TLD_MARKET)
        elif code in rules["regions"]:
            resolved.extend(rules["regions"][code])
        elif code in rules["markets"]:
            resolved.append(code)
        else:
            raise ValueError(f"Unknown market '{market}'")
    return list(dict.fromkeys(resolved))


# --- Queries and fetching ---------------------------------------------------


def _quote(term: str) -> str:
    return f'"{term}"' if " " in term else term


def _any_of(terms: list[str]) -> str:
    """GDELT allows parentheses only around OR'd terms, never around one term."""
    quoted = [_quote(t) for t in terms]
    return quoted[0] if len(quoted) == 1 else "(" + " OR ".join(quoted) + ")"


class NewsQuery(str):
    """A GDELT query string that also carries its parts, so other news sources
    can build their own query. Still a plain str for GDELT and test fakes."""

    def __new__(cls, text: str, *, keywords: list[str], market: str, language: str, terms: list[str] = ()):
        query = super().__new__(cls, text)
        query.keywords = list(keywords)
        query.terms = list(terms)
        query.market = market
        query.language = language
        return query


def build_queries(profile: dict, rules: dict | None = None) -> list[dict]:
    """One GDELT query per market: (keywords) (event terms) + source filters."""
    rules = rules or load_radar_rules()
    # Generic keywords ("store") flood the results; they can't make a match on
    # their own anyway. Search on the specific ones, keeping at least one.
    generic = set(rules.get("generic_keywords", []))
    search_keywords = [k for k in profile["keywords"] if k not in generic] or profile["keywords"][:1]
    keyword_part = _any_of(search_keywords)
    queries = []
    for market in profile["markets"]:
        info = rules["markets"][market]
        language = info["language"]
        terms = list(dict.fromkeys(rules["event_terms"]["english"] + rules["event_terms"].get(language, [])))
        event_part = _any_of(terms)
        countries = info["countries"]
        country_part = ""
        if len(countries) == 1:
            country_part = f" sourcecountry:{countries[0]}"
        elif countries:
            country_part = " (" + " OR ".join(f"sourcecountry:{c}" for c in countries) + ")"
        text = f"{keyword_part} {event_part}{country_part}"
        queries.append({
            "market": market,
            "query": NewsQuery(text, keywords=search_keywords, market=market, language=language, terms=terms),
        })
    return queries


def fetch_gdelt(query: str, *, timespan: str, max_records: int) -> list[dict]:
    params = urllib.parse.urlencode(
        {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": max_records,
            "timespan": timespan,
            "sort": "datedesc",
        }
    )
    request = urllib.request.Request(f"{GDELT_URL}?{params}", headers={"User-Agent": "DNGun-radar/1.0"})
    for attempt, backoff in enumerate((*GDELT_RETRY_BACKOFF_SECONDS, None)):
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                body = response.read().decode("utf-8", errors="replace").strip()
        except urllib.error.HTTPError as error:
            if error.code == 429 and backoff is not None:
                time.sleep(backoff)
                continue
            raise RuntimeError(f"GDELT HTTP {error.code}" + (" (rate limited, try later)" if error.code == 429 else "")) from error
        if body.startswith("{"):
            break
        # GDELT also answers rate limits and query errors with plain text.
        if "limit requests" in body.lower() and backoff is not None:
            time.sleep(backoff)
            continue
        raise RuntimeError(f"GDELT: {body[:200]}")
    articles = json.loads(body).get("articles", [])
    return [
        {
            "url": a.get("url"),
            "title": (a.get("title") or "").strip(),
            "source_domain": a.get("domain"),
            "source_country": a.get("sourcecountry"),
            "language": a.get("language"),
            "published_at": _gdelt_date(a.get("seendate")),
        }
        for a in articles
        if a.get("url") and a.get("title")
    ]


def fetch_newsdata(query: str, *, timespan: str, max_records: int, rules: dict | None = None) -> list[dict]:
    """NewsData.io headline search: (domain keywords) AND (event words), cut to
    the free plan's 100 characters. Headlines only (`q_in_title`), because
    match_headline scores headlines; a body-text search fills the 10 result
    slots with articles that merely mention "store" somewhere."""
    api_key = os.environ.get(NEWSDATA_KEY_ENV, "").strip()
    if not api_key:
        raise RuntimeError(f"NewsData.io: {NEWSDATA_KEY_ENV} is not set")
    rules = rules or load_radar_rules()
    settings = rules.get("newsdata", {})
    keywords = getattr(query, "keywords", None) or [str(query)]
    params = {
        "apikey": api_key,
        "q_in_title": _newsdata_q(keywords, getattr(query, "terms", []), int(settings.get("max_query_chars", 100))),
        "size": min(max_records, int(settings.get("size", 10))),
    }
    # The free plan rejects `timeframe` (403) and returns the last 48 hours anyway.
    if settings.get("use_timeframe"):
        params["timeframe"] = min(_timespan_hours(timespan), int(settings.get("max_hours", 48)))
    market = getattr(query, "market", GENERIC_TLD_MARKET)
    if market != GENERIC_TLD_MARKET:
        params["country"] = settings.get("countries", {}).get(market, market.lower())
    language = settings.get("languages", {}).get(getattr(query, "language", "english"))
    if language:
        params["language"] = language
    url = f"{NEWSDATA_URL}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": "DNGun-radar/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as error:
        try:
            raw = error.read() or b""
            detail = (raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw))[:200]
        except Exception:  # an error response without a readable body
            detail = error.reason or ""
        raise RuntimeError(f"NewsData.io HTTP {error.code}: {detail}".replace(api_key, "***")) from error
    if body.get("status") != "success":
        raise RuntimeError(f"NewsData.io: {str(body.get('results') or body)[:200]}".replace(api_key, "***"))
    return [
        {
            "url": a.get("url") or a.get("link"),
            "title": (a.get("title") or "").strip(),
            "source_domain": urllib.parse.urlparse((a.get("source") or {}).get("url") or "").hostname
            or a.get("source_id"),
            "source_country": ", ".join(a.get("country") or []) or None,
            "language": a.get("language"),
            "published_at": a.get("published_at") or a.get("pubDate"),
        }
        for a in body.get("results") or []
        if (a.get("url") or a.get("link")) and a.get("title")
    ]


def _newsdata_q(keywords: list[str], terms: list[str], limit: int) -> str:
    """`(k1 OR k2) AND (t1 OR t2 ...)` within `limit` characters. Keywords come
    first (trailing ones dropped if needed); then as many event words as fit.
    Without room for one event word, the keywords are sent alone."""

    def group(items: list[str]) -> str:
        quoted = [_quote(item) for item in items]
        return quoted[0] if len(quoted) == 1 else "(" + " OR ".join(quoted) + ")"

    kept = list(keywords)
    while len(kept) > 1 and len(group(kept)) > limit:
        kept.pop()
    query = group(kept)[:limit]
    events: list[str] = []
    for term in terms:
        candidate = f"{query} AND {group(events + [term])}"
        if len(candidate) > limit:
            break
        events.append(term)
    return f"{query} AND {group(events)}" if events else query


def _timespan_hours(timespan: str) -> int:
    match = re.fullmatch(r"(\d+)\s*([hdw])", timespan.strip().lower())
    if not match:
        return 48
    return int(match.group(1)) * {"h": 1, "d": 24, "w": 168}[match.group(2)]


NEWS_SOURCES = {"gdelt": fetch_gdelt, "newsdata": fetch_newsdata}
SOURCE_COOLDOWN_SECONDS = 600  # after a failure, skip that source for 10 minutes
_source_down_until: dict[str, float] = {}


def fetch_news(query: str, *, timespan: str, max_records: int) -> list[dict]:
    """Try each source in `news_sources` (radar.yaml) and use the first that
    answers. A source that answers with no articles counts as an answer.
    Raises only if every source failed, listing each failure."""
    rules = load_radar_rules()
    errors = []
    for name in rules.get("news_sources", ["gdelt"]):
        if name == "newsdata" and not os.environ.get(NEWSDATA_KEY_ENV, "").strip():
            errors.append(f"newsdata: skipped, {NEWSDATA_KEY_ENV} not set")
            continue
        if time.monotonic() < _source_down_until.get(name, 0.0):
            errors.append(f"{name}: skipped, failed in the last {SOURCE_COOLDOWN_SECONDS // 60} min")
            continue
        try:
            return NEWS_SOURCES[name](query, timespan=timespan, max_records=max_records)
        except Exception as error:  # fall through to the next source
            # GDELT retries a 429 for ~45 s before failing; don't pay that on
            # every query of a scan while it is down.
            _source_down_until[name] = time.monotonic() + SOURCE_COOLDOWN_SECONDS
            errors.append(f"{name}: {error}")
    raise RuntimeError("all news sources failed: " + "; ".join(errors))


def _gdelt_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


class RateLimiter:
    def __init__(self, interval: float = GDELT_MIN_INTERVAL_SECONDS):
        self.interval = interval
        self._last = 0.0

    def wait(self) -> None:
        delay = self._last + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last = time.monotonic()


# --- Matching ---------------------------------------------------------------


@dataclass
class Match:
    score: int
    match_type: str  # NAME | KEYWORD
    event_type: str | None
    event_label: str | None
    event_tier: int | None
    company_name: str | None
    explanation: list[str] = field(default_factory=list)


_COMPANY_RE = re.compile(
    r"^(?:exclusive:\s*|breaking:\s*)?(?P<subject>.+?)\s+"
    r"(?:raises|raised|secures|closes|lands|bags|nets|launches|unveils|announces|rebrands|expands|"
    r"acquires|hires|appoints|emerges|gets|wins|opens|enters|introduces|debuts)\b",
    re.IGNORECASE,
)


def extract_company(title: str) -> str | None:
    """Best guess at the company a headline is about; the operator can edit it."""
    match = _COMPANY_RE.search(re.sub(r"\s+-\s+[^-]+$", "", title))
    if not match:
        return None
    words = match.group("subject").strip(" '\"‘’“”").split()
    # "Italian robotics startup Mosaico" -> keep the trailing capitalised run.
    tail: list[str] = []
    for word in reversed(words):
        if word[:1].isupper() or word[:1].isdigit():
            tail.insert(0, word)
        else:
            break
    name = " ".join(tail or words[-3:]).strip(",:;'’")
    return name or None


def _title_tokens(title: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", title.lower()) if t]


def match_headline(title: str, domain: str, profile: dict, rules: dict | None = None) -> Match | None:
    rules = rules or load_radar_rules()
    scoring = rules["scoring"]
    tokens = _title_tokens(title)
    stem, _ = split_tld(domain.lower(), rules)
    compact_stem = re.sub(r"[^a-z0-9]", "", stem)
    explanation: list[str] = []
    score = 0

    # A company carrying the domain's name in the headline is the strongest
    # buyer: e.g. "RobotStore raises seed" while we own robotstore.app.
    joined_pairs = {a + b for a, b in zip(tokens, tokens[1:])} | {
        a + b + c for a, b, c in zip(tokens, tokens[1:], tokens[2:])
    }
    name_hit = len(compact_stem) >= 4 and (compact_stem in tokens or compact_stem in joined_pairs)
    if name_hit:
        score += scoring["name_match"]
        explanation.append(f"Headline names a company called '{stem}' (+{scoring['name_match']}).")

    # Keywords only score on their own; with a name hit they would double count.
    keyword_hits = [] if name_hit else [
        k for k in profile["keywords"]
        if k != compact_stem and any(t == k or (len(k) >= 4 and t.startswith(k)) for t in tokens)
    ]
    generic = set(rules.get("generic_keywords", []))
    if keyword_hits and all(k in generic for k in keyword_hits):
        return None  # only common words like "store": not evidence of a buyer
    if keyword_hits:
        points = min(len(keyword_hits) * scoring["keyword_hit"], scoring["keyword_cap"])
        score += points
        explanation.append(f"Domain keywords in headline: {', '.join(keyword_hits)} (+{points}).")

    if not name_hit and not keyword_hits:
        return None

    event = next((e for e in rules["events"] if e["regex"].search(title)), None)
    if event:
        score += event["weight"]
        explanation.append(f"Event: {event['label']} (+{event['weight']}).")
    elif not name_hit:
        return None  # a keyword without a company event is just topical news
    else:
        explanation.append("No company event detected (+0).")

    if score < scoring["min_score"]:
        return None
    explanation.append(f"Match score: {score}.")
    return Match(
        score=score,
        match_type="NAME" if name_hit else "KEYWORD",
        event_type=event["type"] if event else None,
        event_label=event["label"] if event else None,
        event_tier=event["tier"] if event else None,
        company_name=extract_company(title),
        explanation=explanation,
    )
