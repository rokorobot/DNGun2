"""MVP 2.0 Opportunity Radar: portfolio import, watch profiles, matching, review."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.radar import (
    build_queries,
    build_watch_profile,
    extract_company,
    match_headline,
    parse_portfolio,
    segment_words,
)

# --- Pure engine ------------------------------------------------------------


def test_parse_portfolio_handles_lists_csv_and_bad_rows():
    rows, invalid = parse_portfolio("RobotStore.app\nhttps://www.SolarLease.de/path\nrobotstore.app\nnope\n")
    assert [r["domain"] for r in rows] == ["robotstore.app", "solarlease.de"]  # deduped, normalised
    assert invalid == ["nope"]

    rows, _ = parse_portfolio('domain;price;markets;notes\ndronefleet.io;6 500 €;US, DACH;fleet\n')
    assert rows[0]["price"] == 6500.0
    assert rows[0]["markets"] == ["US", "DACH"]
    assert rows[0]["notes"] == "fleet"


def test_watch_profile_from_name_and_ending():
    assert segment_words("robotstore", {"robot", "store"}) == ["robot", "store"]
    profile = build_watch_profile("robotstore.app")
    assert profile["keywords"] == ["robotstore", "robot", "store"]
    assert profile["markets"] == ["GLOBAL"]
    assert profile["origin"] == "AUTO"

    # Offers created elsewhere may keep mixed case; matching is case-insensitive.
    assert build_watch_profile("RobotStore.App")["keywords"] == ["robotstore", "robot", "store"]
    assert match_headline("RobotStore raises seed", "RobotStore.App", profile).match_type == "NAME"
    # Finance words split; generic words help splitting but are not searched.
    assert build_watch_profile("StockExchange.xyz")["keywords"] == ["stockexchange", "stock", "exchange"]
    assert build_watch_profile("bestmortgagerates.com")["keywords"] == ["bestmortgagerates", "mortgage", "rates"]
    assert build_watch_profile("solarlease.de")["markets"] == ["DE"]
    assert build_watch_profile("petinsure.co.uk")["markets"] == ["GB"]
    custom = build_watch_profile("robotstore.app", markets=["DACH", "us"], keywords=["Robotics"])
    assert custom["markets"] == ["DE", "AT", "CH", "US"]
    assert custom["keywords"] == ["robotics"]
    assert custom["origin"] == "MANUAL"
    with pytest.raises(ValueError):
        build_watch_profile("robotstore.app", markets=["MARS"])


def test_queries_follow_market_country_and_language():
    queries = build_queries(build_watch_profile("solarlease.de"))
    assert len(queries) == 1
    assert "sourcecountry:germany" in queries[0]["query"]
    assert "finanzierung" in queries[0]["query"]  # German event words added
    assert "raises" in queries[0]["query"]  # English always included
    robot = build_queries(build_watch_profile("robotstore.app"))[0]["query"]
    assert "sourcecountry" not in robot
    assert robot.startswith("(robotstore OR robot) (")  # generic "store" is not searched
    assert robot.keywords == ["robotstore", "robot"]
    only_generic = build_queries({"keywords": ["store", "shop"], "markets": ["GLOBAL"]})[0]["query"]
    assert only_generic.keywords == ["store"]  # never an empty search
    single = build_queries({"keywords": ["stockexchange"], "markets": ["GLOBAL"]})[0]["query"]
    assert single.startswith("stockexchange (")  # one term: no parentheses (GDELT rejects them)


@pytest.mark.parametrize(
    "title, expected",
    [
        ("RobotStore raises $4M seed to sell warehouse robots", ("NAME", "FUNDING", "RobotStore")),
        ("Robot Store expands into Germany", ("NAME", "EXPANSION", "Robot Store")),
        ("Exclusive: Italian robotics startup Mosaico raises €7.5m - Sifted", ("KEYWORD", "FUNDING", "Mosaico")),
        ("Robotics stocks fall on tariff fears", None),  # topical, no company event
        ("Amazon launches new store format", None),  # weak single keyword
        # Live NewsData.io scan, 2026-12-25: real robotics funding news ...
        ("LionsBot raises $84.4 million to expand cleaning robot range", ("KEYWORD", "FUNDING", "LionsBot")),
        ("Physical Intelligence Raises $1.5 Billion for a Robot Brain", ("KEYWORD", "FUNDING", "Physical Intelligence")),
        ("Robotics startup Acme secures Series A to scale", ("KEYWORD", "FUNDING", "Acme")),
        # ... and junk that "store" + a loose "raises"/"funding" used to let through.
        ("Oglesby Raises Ambulance Fees, Sets Tax Rate, Plans Sidewalk to New Grocery Store", None),
        ("Jon Henry General Store adjusts SNAP discount schedule amid funding cuts", None),
        ("Trump Truth Store Owner Says She Has 'Very Little Money Left' as Fundraiser to Help Pay Rent Nets $20,000", None),
        ("Corner store raises $2M to open more locations", None),  # generic keyword alone
        ("Robot parts store raises $5M", ("KEYWORD", "FUNDING", "Robot parts store")),  # generic next to a specific keyword
    ],
)
def test_headline_matching(title, expected):
    match = match_headline(title, "robotstore.app", build_watch_profile("robotstore.app"))
    if expected is None:
        assert match is None
    else:
        assert (match.match_type, match.event_type, match.company_name) == expected
        assert match.explanation[-1].startswith("Match score")


def test_name_match_outranks_keyword_match():
    profile = build_watch_profile("robotstore.app")
    name = match_headline("RobotStore raises seed", "robotstore.app", profile)
    keyword = match_headline("Robotics startup Acme raises seed", "robotstore.app", profile)
    assert name.score > keyword.score


def test_extract_company_without_verb_returns_none():
    assert extract_company("Weekly robotics roundup") is None


# --- API --------------------------------------------------------------------

ARTICLES = [
    {"url": "https://news.example/a", "title": "RobotStore raises $4M seed round",
     "source_domain": "news.example", "source_country": "United States", "language": "English",
     "published_at": "2026-11-20T10:00:00+00:00"},
    {"url": "https://news.example/b", "title": "Robotics stocks fall on tariff fears",
     "source_domain": "news.example", "source_country": "United States", "language": "English",
     "published_at": "2026-11-20T11:00:00+00:00"},
]


def _client(tmp_path, articles=ARTICLES, fail=False):
    calls = []

    def fake_fetch(query, *, timespan, max_records):
        calls.append(query)
        if fail:
            raise RuntimeError("GDELT: rate limited")
        return articles

    client = TestClient(create_app(tmp_path / "radar.sqlite3", radar_fetch=fake_fetch, radar_interval=0))
    return client, calls


def test_import_list_and_edit_profile(tmp_path):
    client, _ = _client(tmp_path)
    result = client.post(
        "/portfolio/import",
        json={"text": "domain;price;markets\nrobotstore.app;12000;\nsolarlease.de;;DACH\nbad;;\nx.de;;MARS\n"},
    ).json()
    assert result["created"] == ["robotstore.app", "solarlease.de"]
    assert result["invalid"][0] == "bad" and "MARS" in result["invalid"][1]

    again = client.post("/portfolio/import", json={"text": "robotstore.app"}).json()
    assert again == {"created": [], "updated": ["robotstore.app"], "invalid": []}  # no duplicate

    portfolio = {row["domain"]: row for row in client.get("/portfolio").json()}
    assert portfolio["robotstore.app"]["price"] == 12000
    assert portfolio["solarlease.de"]["markets"] == ["DE", "AT", "CH"]

    oid = portfolio["robotstore.app"]["offer_id"]
    edited = client.put(
        f"/portfolio/{oid}/profile", json={"keywords": ["robot", "warehouse"], "markets": ["US"]}
    ).json()
    assert edited["keywords"] == ["robot", "warehouse"] and edited["markets"] == ["US"]
    assert client.put(f"/portfolio/{oid}/profile", json={"keywords": [" "]}).status_code == 409
    assert client.put(f"/portfolio/{oid}/profile", json={"keywords": ["x1x"], "markets": ["MARS"]}).status_code == 409
    assert client.put("/portfolio/O-MISSING/profile", json={"keywords": ["robot"]}).status_code == 404


def test_scan_creates_only_matching_opportunities_once(tmp_path):
    client, calls = _client(tmp_path)
    client.post("/portfolio/import", json={"text": "robotstore.app"})

    summary = client.post("/radar/scan").json()
    assert summary == {"domains": 1, "queries": 1, "articles": 2, "new_opportunities": 1, "errors": []}
    assert calls and "robotstore" in calls[0]

    opportunities = client.get("/opportunities").json()
    assert len(opportunities) == 1
    opp = opportunities[0]
    assert opp["domain"] == "robotstore.app"
    assert opp["company_name"] == "RobotStore"
    assert opp["match_type"] == "NAME" and opp["event_type"] == "FUNDING"
    assert opp["news"]["url"] == "https://news.example/a"

    assert client.post("/radar/scan").json()["new_opportunities"] == 0  # rescans dedupe
    assert client.get("/portfolio").json()[0]["new_opportunities"] == 1


def test_scan_errors_are_reported_not_fatal(tmp_path):
    client, _ = _client(tmp_path, fail=True)
    client.post("/portfolio/import", json={"text": "robotstore.app\ndronefleet.io"})

    summary = client.post("/radar/scan").json()

    assert summary["domains"] == 2 and summary["new_opportunities"] == 0
    assert len(summary["errors"]) == 2 and "rate limited" in summary["errors"][0]


def test_accept_creates_prospect_signal_and_evidence(tmp_path):
    client, _ = _client(tmp_path)
    client.post("/portfolio/import", json={"text": "robotstore.app"})
    client.post("/radar/scan")
    opp = client.get("/opportunities").json()[0]

    assert client.post(
        f"/opportunities/{opp['id']}/accept", json={"company_name": "RobotStore Inc", "segment": "NOPE"}
    ).status_code == 409
    accepted = client.post(
        f"/opportunities/{opp['id']}/accept",
        json={"company_name": "RobotStore Inc", "segment": "ROBOTICS", "website": "getrobotstore.io"},
    ).json()

    assert accepted["status"] == "ACCEPTED"
    prospect = client.get(f"/prospects/{accepted['prospect_id']}").json()
    assert prospect["company_name"] == "RobotStore Inc" and prospect["segment"] == "ROBOTICS"
    signal = client.get(f"/prospects/{prospect['id']}/signals").json()[0]
    assert signal["tier"] == 1 and signal["score"] == 5
    assert signal["source_url"] == "https://news.example/a"
    evidence = client.get("/evidence-entries", params={"offer_id": opp["offer_id"]}).json()
    assert evidence[0]["source"] == "https://news.example/a"
    # Scored by the existing engine: tier-1 signal 5 x 3 = 15.
    assert client.post(f"/prospects/{prospect['id']}/score").json()["base_score"] == 15

    assert client.post(f"/opportunities/{opp['id']}/dismiss").status_code == 409  # already reviewed
    assert client.get("/opportunities").json() == []
    assert len(client.get("/opportunities", params={"status": "ACCEPTED"}).json()) == 1


def test_accept_reuses_existing_prospect_and_dismiss(tmp_path):
    client, _ = _client(tmp_path)
    existing = client.post("/prospects", json={"company_name": "RobotStore", "segment": "ROBOTICS"}).json()
    client.post("/portfolio/import", json={"text": "robotstore.app"})
    client.post("/radar/scan")
    opp = client.get("/opportunities").json()[0]

    accepted = client.post(
        f"/opportunities/{opp['id']}/accept", json={"company_name": "robotstore", "segment": "ROBOTICS"}
    ).json()
    assert accepted["prospect_id"] == existing["id"]
    assert len(client.get("/prospects").json()) == 1

    assert client.post("/opportunities/OP-MISSING/dismiss").status_code == 404


# --- News sources: GDELT with NewsData.io fallback --------------------------


import json as _json

import backend.app.radar as radar_mod


@pytest.fixture
def fresh_sources(monkeypatch):
    monkeypatch.setattr(radar_mod, "_source_down_until", {})
    return monkeypatch


def test_fetch_news_falls_back_when_gdelt_fails(fresh_sources):
    def gdelt(query, *, timespan, max_records):
        raise RuntimeError("GDELT HTTP 429 (rate limited, try later)")

    def newsdata(query, *, timespan, max_records):
        return [{"url": "u", "title": "RobotStore raises seed"}]

    fresh_sources.setattr(radar_mod, "NEWS_SOURCES", {"gdelt": gdelt, "newsdata": newsdata})
    fresh_sources.setenv("NEWSDATA_API_KEY", "k")
    query = build_queries({"keywords": ["robotstore"], "markets": ["GLOBAL"]})[0]["query"]

    assert radar_mod.fetch_news(query, timespan="7d", max_records=10)[0]["title"] == "RobotStore raises seed"


def test_fetch_news_skips_newsdata_without_key_and_reports_every_failure(fresh_sources):
    def gdelt(query, *, timespan, max_records):
        raise RuntimeError("GDELT HTTP 429")

    fresh_sources.setattr(radar_mod, "NEWS_SOURCES", {"gdelt": gdelt, "newsdata": None})
    fresh_sources.delenv("NEWSDATA_API_KEY", raising=False)

    with pytest.raises(RuntimeError) as error:
        radar_mod.fetch_news("robotstore", timespan="7d", max_records=10)
    assert "gdelt: GDELT HTTP 429" in str(error.value)
    assert "NEWSDATA_API_KEY not set" in str(error.value)


def test_failed_source_is_skipped_for_the_rest_of_a_scan(fresh_sources):
    calls = []

    def gdelt(query, *, timespan, max_records):
        calls.append(query)
        raise RuntimeError("GDELT HTTP 429")

    fresh_sources.setattr(radar_mod, "NEWS_SOURCES", {"gdelt": gdelt, "newsdata": lambda q, **_: []})
    fresh_sources.setenv("NEWSDATA_API_KEY", "k")

    radar_mod.fetch_news("a", timespan="7d", max_records=10)
    radar_mod.fetch_news("b", timespan="7d", max_records=10)
    assert calls == ["a"]  # GDELT's ~45 s of retries are paid once, not per query


def test_newsdata_query_fits_free_plan_limit():
    terms = ["raises", "funding", "seed", "series a", "launches", "startup", "founded", "rebrand", "acquires"]
    q = radar_mod._newsdata_q(["robotstore", "robot", "store"], terms, 100)
    assert len(q) <= 100
    assert q.startswith("(robotstore OR robot OR store) AND (raises OR funding OR seed")
    assert '"series a"' in q  # phrases stay quoted

    many = radar_mod._newsdata_q([f"keyword{i}" for i in range(20)], terms, 100)
    assert len(many) <= 100 and many.startswith("(keyword0 OR")
    assert radar_mod._newsdata_q(["stockexchange"], [], 100) == "stockexchange"


def test_fetch_newsdata_builds_request_and_parses_results(fresh_sources):
    seen = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return _json.dumps({"status": "success", "results": [
                {"title": "RobotStore raises $4M seed", "url": "https://news.example/a",
                 "source": {"name": "News", "url": "https://news.example"},
                 "country": ["united kingdom"], "language": "english",
                 "published_at": "2026-12-24T10:00:00Z"},
                {"title": "", "url": "https://news.example/empty"},
            ]}).encode()

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        return _Response()

    fresh_sources.setenv("NEWSDATA_API_KEY", "secret-key")
    fresh_sources.setattr(radar_mod.urllib.request, "urlopen", fake_urlopen)
    query = build_queries({"keywords": ["robotstore", "robot"], "markets": ["GB"]})[0]["query"]

    articles = radar_mod.fetch_newsdata(query, timespan="7d", max_records=75)

    assert articles == [{"url": "https://news.example/a", "title": "RobotStore raises $4M seed",
                         "source_domain": "news.example", "source_country": "united kingdom",
                         "language": "english", "published_at": "2026-12-24T10:00:00Z"}]
    params = dict(p.split("=", 1) for p in seen["url"].split("?", 1)[1].split("&"))
    assert params["q_in_title"].startswith("%28robotstore+OR+robot%29+AND+%28raises")
    assert params["country"] == "gb" and params["language"] == "en"
    assert params["size"] == "10" and "timeframe" not in params  # free plan: 403 on timeframe


def test_fetch_newsdata_hides_the_api_key_in_errors(fresh_sources):
    def fake_urlopen(request, timeout):
        raise radar_mod.urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    fresh_sources.setenv("NEWSDATA_API_KEY", "secret-key")
    fresh_sources.setattr(radar_mod.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError) as error:
        radar_mod.fetch_newsdata("robotstore", timespan="7d", max_records=10)
    assert "401" in str(error.value) and "secret-key" not in str(error.value)
