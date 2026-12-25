"""Sellbird enrichment pilot: company domains in, decision makers + emails out.

Runs inside Sellbird's own virtualenv (Sellbird is AGPL-3.0; we only call it
from a separate process and keep its database apart from DNGun2's). It feeds
each company into Sellbird's company -> contacts path (the same code its
`known_companies` backfill uses), with the 2-per-company cap raised, and writes
a JSON + Markdown report. It never sends email.

    SELLBIRD_HOME=/tmp/sb/home /tmp/sb/venv/bin/python backend/scripts/sellbird_pilot.py \
        backend/sample_data/sellbird_pilot_companies.csv --out /tmp/sb/pilot

Sites that block Sellbird or name nobody fall back to Hunter.io domain
search when HUNTER_API_KEY is set (executive/senior people only, at most
--hunter-limit per company, one Hunter credit each).

With --dngun-url, rows whose CSV has a prospect_id are posted to DNGun2 as
decision makers (+ EMAIL contact paths). `verified` and `risky` (catch-all
domain: the server accepts any address, so it can't be proven) are posted by
default; risky ones get verified=false and confidence 40. Use
--allow-status verified for the strict bar. This script never sends email;
every send still needs a person's approval.
"""

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from pathlib import Path

import httpx

import sellbird.agents.scout as scout_mod
from sellbird.agents.scout import Scout
from sellbird.config import load_config, load_env
from sellbird.integrations.email_finder import _status_from_verdict, generate_patterns, verify_reoon
from sellbird.models.company import Company
from sellbird.state import StateManager

# Roles that can buy a strategic domain. Sellbird's title matcher is word based.
DOMAIN_BUYER_TITLES = [
    "CEO", "Chief Executive Officer", "Founder", "Co-Founder", "President",
    "CMO", "Chief Marketing Officer", "Chief Digital Officer", "Chief Brand Officer",
    "Chief Growth Officer", "Chief Strategy Officer",
    "Head of Digital", "Head of Brand", "Head of Marketing", "Head of Growth",
    "Head of Corporate Development", "VP Marketing", "VP Digital", "VP Brand",
    # Sellbird matches words in order, so "VP Marketing" misses "VP of Marketing".
    "VP of Marketing", "VP of Digital", "VP of Brand", "VP of Growth",
    "Vice President Marketing", "Vice President of Marketing",
    "Chief Growth", "Chief Revenue Officer", "Chief Business Officer",
    "Chief Commercial Officer",
    "Director of Growth", "Director of Marketing", "Director of Digital",
    "Corporate Development", "Domain Portfolio Manager",
]


CONFIDENCE = {"verified": 95.0, "risky": 40.0, "guess": 15.0, "invalid": 0.0}


async def retry_patterns(contact, domain, env, tries=4):
    """Sellbird checks one address per person. When it is invalid, try the next
    common patterns (first@, flast@, ...) with Reoon; keep the first that passes.
    In the 2026-12-24 pilot this turned 3/3 invalid founders into verified."""
    first, _, rest = contact["name"].partition(" ")
    if not (env.reoon_api_key and first and rest):
        return
    for email in generate_patterns(first, rest.split()[-1], domain)[:tries]:
        if email == contact["email"]:
            continue
        status = _status_from_verdict(await verify_reoon(email, env.reoon_api_key) or {})
        if status in ("verified", "risky"):
            contact["email"], contact["email_status"] = email, status
            return


HUNTER_URL = "https://api.hunter.io/v2/domain-search"
# Hunter's verification verdict -> our email status. "unknown" is checked
# with Reoon when a Reoon key is set.
HUNTER_STATUS = {"valid": "verified", "accept_all": "risky", "invalid": "invalid"}


async def hunter_people(domain, api_key, limit, env, transport=None):
    """Named people Hunter has on file for a domain, for sites that block
    Sellbird or name nobody. Asks only for executive/senior people in
    executive, management, marketing and sales roles: Hunter charges one
    credit per email returned (free plan: 50 a month)."""
    params = {"domain": domain, "limit": limit, "type": "personal",
              "seniority": "executive,senior",
              "department": "executive,management,marketing,sales"}
    async with httpx.AsyncClient(timeout=30, transport=transport) as client:
        response = await client.get(HUNTER_URL, params=params, headers={"X-API-KEY": api_key})
    if response.status_code != 200:
        detail = response.text[:200].replace(api_key, "***")
        raise RuntimeError(f"Hunter HTTP {response.status_code}: {detail}")
    contacts = []
    for item in (response.json().get("data") or {}).get("emails") or []:
        name = f"{item.get('first_name') or ''} {item.get('last_name') or ''}".strip()
        email = (item.get("value") or "").lower()
        if not (name and email):
            continue
        status = HUNTER_STATUS.get((item.get("verification") or {}).get("status"), "guess")
        if status == "guess" and getattr(env, "reoon_api_key", ""):
            status = _status_from_verdict(await verify_reoon(email, env.reoon_api_key) or {}) or "guess"
        if status == "invalid":
            continue
        contacts.append({"name": name, "title": item.get("position") or "", "email": email,
                         "email_status": status, "source": "HUNTER",
                         "source_url": f"https://hunter.io (confidence {item.get('confidence')})"})
    return contacts


async def enrich(rows, max_per_company, config_path, hunter_key="", hunter_limit=5):
    scout_mod.MAX_CONTACTS_PER_COMPANY = max_per_company
    config = load_config(config_path)
    config.icp.titles = DOMAIN_BUYER_TITLES
    state = StateManager()
    await state.init_db()
    env = load_env()
    scout = Scout(brain=None, state=state, config=config, env=env)

    results = []
    for row in rows:
        domain = row["domain"].strip().lower()
        started = time.monotonic()
        entry = {**row, "domain": domain, "people_on_site": [], "contacts": [], "error": ""}
        try:
            company_id = await state.add_company(Company(
                name=row["company_name"], domain=domain, website=f"https://{domain}",
                source="dngun2_pilot"))
            # Everyone the site names, before the title filter: shows whether a
            # miss is "nobody listed" or "listed, but not a buyer role".
            members = await scout._scrape_team_page(domain)
            entry["people_on_site"] = [
                {"name": f"{m.get('first_name', '')} {m.get('last_name', '')}".strip(),
                 "title": m.get("title", ""), "url": m.get("evidence_url", "")}
                for m in members]
            contacts = await scout._contacts_from_company(
                company_id=company_id, domain=domain, company_name=row["company_name"],
                industry="Insurance", source="dngun2_pilot")
            entry["contacts"] = [
                {"name": c.full_name(), "title": c.title, "email": c.email,
                 "email_status": c.email_status, "source_url": c.source_url}
                for c in contacts]
            for c in entry["contacts"]:
                if is_person(c) and c["email_status"] == "invalid":
                    await retry_patterns(c, domain, env)
            # Blocked site (bot check) or nobody named: ask Hunter instead.
            if hunter_key and not any(is_person(c) for c in entry["contacts"]):
                found = await hunter_people(domain, hunter_key, hunter_limit, env)
                entry["contacts"] = found + entry["contacts"]
                entry["hunter"] = len(found)
        except Exception as e:  # one bad site must not stop the pilot
            entry["error"] = f"{type(e).__name__}: {e}"[:300]
        entry["seconds"] = round(time.monotonic() - started, 1)
        named = [c for c in entry["contacts"] if is_person(c)]
        print(f"{domain:28} on_site={len(entry['people_on_site']):3} hunter={entry.get('hunter', '-')} buyers={len(named)} "
              f"emails={[c['email_status'] for c in named]} {entry['error']}", flush=True)
        results.append(entry)
    return results


def is_person(contact):
    """Sellbird adds the company's generic inbox as a 'General inbox' contact."""
    return bool(contact["name"].strip()) and contact["title"] != "General inbox"


def summarize(results):
    lines = ["# Sellbird enrichment pilot", "",
             "| Company | Tier | Named on site | Buyer-role contacts | Email status |",
             "|---|---|---|---|---|"]
    for r in results:
        named = [c for c in r["contacts"] if is_person(c)]
        who = "; ".join(f"{c['name']} ({c['title']})" for c in named) or ("error" if r["error"] else "-")
        status = ", ".join(c["email_status"] for c in named) or "-"
        lines.append(f"| {r['company_name']} | {r['tier']} | {len(r['people_on_site'])} | {who} | {status} |")
    n = len(results)

    def count(pred):
        return sum(1 for r in results if pred(r))

    def named(r):
        return [c for c in r["contacts"] if is_person(c)]

    lines += ["", f"- Companies: {n}",
              f"- Anyone named on site: {count(lambda r: r['people_on_site'])}",
              f"- At least one buyer-role person: {count(lambda r: named(r))}",
              f"- At least one verified email: {count(lambda r: any(c['email_status'] == 'verified' for c in named(r)))}",
              f"- At least one verified or risky email: "
              f"{count(lambda r: any(c['email_status'] in ('verified', 'risky') for c in named(r)))}",
              f"- Generic inbox only: {count(lambda r: r['contacts'] and not named(r))}",
              f"- Errors: {count(lambda r: r['error'])}"]
    return "\n".join(lines) + "\n"


def post_to_dngun(results, base_url, allowed):
    posted = 0
    with httpx.Client(base_url=base_url, timeout=30) as client:
        for r in results:
            if not r.get("prospect_id"):
                continue
            existing = client.get(f"/prospects/{r['prospect_id']}/decision-makers")
            existing.raise_for_status()
            known = {dm["name"].strip().lower() for dm in existing.json()}
            for c in r["contacts"]:
                if c["name"].strip().lower() in known:
                    continue  # re-runs must not duplicate decision makers
                if not is_person(c) or c["email_status"] not in allowed:
                    continue
                dm = client.post(f"/prospects/{r['prospect_id']}/decision-makers", json={
                    "name": c["name"], "role": c["title"] or "Unknown",
                    "email": c["email"] or None, "entry_source": c.get("source", "SELLBIRD")})
                dm.raise_for_status()
                if c["email"]:
                    client.post(f"/decision-makers/{dm.json()['id']}/contact-paths", json={
                        "type": "EMAIL", "value": c["email"], "source": c.get("source", "SELLBIRD"),
                        "confidence": CONFIDENCE[c["email_status"]],
                        "verified": c["email_status"] == "verified"}).raise_for_status()
                posted += 1
    return posted


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", help="company_name,domain[,tier,prospect_id]")
    p.add_argument("--out", default="sellbird_pilot", help="output folder")
    p.add_argument("--max-per-company", type=int, default=5)
    p.add_argument("--config", default=None, help="sellbird.yaml (default: Sellbird's own)")
    p.add_argument("--dngun-url", default="", help="e.g. http://127.0.0.1:8000")
    p.add_argument("--hunter-limit", type=int, default=5,
                   help="max people per company from Hunter (1 credit each); needs HUNTER_API_KEY")
    p.add_argument("--allow-status", default="verified,risky",
                   help="comma list of email statuses to post (default: verified,risky)")
    args = p.parse_args()

    with open(args.csv, newline="", encoding="utf-8") as f:
        rows = [{"tier": "", "prospect_id": "", **r} for r in csv.DictReader(f) if r.get("domain")]
    # Taken from the environment so Sellbird can't see it: Sellbird would spend
    # Hunter credits on pattern guesses for every company. Only the fallback
    # for sites with nobody named uses it.
    hunter_key = os.environ.pop("HUNTER_API_KEY", "").strip()
    results = asyncio.run(enrich(rows, args.max_per_company, args.config, hunter_key, args.hunter_limit))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    report = summarize(results)
    (out / "report.md").write_text(report, encoding="utf-8")
    print("\n" + report)
    if args.dngun_url:
        n = post_to_dngun(results, args.dngun_url, set(args.allow_status.split(",")))
        print(f"Posted {n} decision makers to {args.dngun_url}")


if __name__ == "__main__":
    sys.exit(main())
