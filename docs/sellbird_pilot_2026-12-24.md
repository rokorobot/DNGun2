# Sellbird enrichment pilot (2026-12-24)

Question: can Sellbird turn a qualified company domain into a domain-buying
decision maker with a verified email?

Setup: Sellbird `main` (AGPL-3.0, separate venv and DB), driven by
`backend/scripts/sellbird_pilot.py` on 25 real car/EV insurance companies
(`backend/sample_data/sellbird_pilot_companies.csv`), the buyer pool for an
eCarInsurance.org-type domain. Contact cap raised from 2 to 5. Buyer titles:
CEO/Founder/President, CMO, Chief Digital/Brand/Growth/Strategy, Head of
Digital/Brand/Marketing/Growth/Corp Dev, VP/Director Marketing/Digital/Growth.
No emails sent. The DNGun2 DB had only seed data (`example.com`), so it was not used.

## Result

| Tier | Companies | Buyer-role person found |
|---|---|---|
| Enterprise (GEICO, Progressive, Allstate, Liberty Mutual, Travelers, Nationwide, State Farm, Admiral, Direct Line, Aviva) | 10 | 0 |
| Insurtech (Lemonade, Root, Clearcover, Marshmallow, Zego, By Miles, Cuvva, Insurify, The Zebra, Jerry) | 10 | 4 (Clearcover, Zego, Cuvva, Jerry) |
| Mid-size (Hagerty, Goosehead, Openly, Kin, Branch) | 5 | 3 (Hagerty CMO, Openly, Kin) |
| **Total** | **25** | **7 (28%)** |

- Verified emails: 0. All 13 found emails are `guess` (`first.last@domain`).
  The sandbox blocks SMTP port 25 and no verifier key (Reoon/ZeroBounce/Hunter)
  was set, so Sellbird could not check any address.
- Most hits are Founder/CEO. Only one marketing/brand leader was found (Hagerty CMO).
- Admiral's site named 7 product heads, including an "EV Product Manager", the most
  relevant person in the whole test. Sellbird's title filter dropped them all.
- Errors: 0. Every site fetched. Misses are sites that publish no leadership page
  where Sellbird looks (it reads ~6 menu-linked pages).
- "Named on site" in `report.md` includes junk like "Motor Club / Roadside Service".

## Re-run with Reoon verification

Same 11 people at the 7 companies, checked with a Reoon key (~18 free checks used).

- Sellbird checks **one** address per person (`first.last@` by default) and
  stops. Result: 0 verified, 7 risky (catch-all domain), 3 invalid, 1 inconclusive.
- For the 3 invalid founders, trying the next patterns found all 3 as
  **verified** (`first@` twice, `flast@` once). `sellbird_pilot.py` now does this
  retry automatically (`retry_patterns`).
- Final, per company: **2 verified** (Clearcover, Kin), **4 risky/catch-all**
  (Zego, Cuvva, Jerry, Openly), **1 inconclusive** (Hagerty, Microsoft 365;
  Reoon can't tell, ZeroBounce is the recommended check there).
- So 2/25 companies reached DNGun2's default `verified`-only bar.
  Catch-all domains accept every address, so "risky" cannot be checked further.

## Verdict

- Usable for startups and mid-size companies, as long as a verifier is added.
- Not usable for enterprise targets. 0/10. Those need a people source such as
  LinkedIn, Apollo or Hunter domain search, which Sellbird supports for a fee.
- The adapter is small. Companies go in through `state.add_company` plus the
  company -> contacts path, and results go out through DNGun2's existing
  endpoints. Tested against a copy of the DNGun2 DB: only `verified` contacts
  are posted, and DNGun2's authority engine scored them automatically (CMO -> 75).

## Next steps

1. Decided 2026-12-24: `risky` (catch-all) contacts are imported by default as
   EMAIL contact paths with `verified=false`, confidence 40 (verified = 95).
   Every send needs a person's approval; the adapter never sends.
   With this, 6/7 companies with a found buyer are reachable (was 2/7).
2. Send DNGun2 *every* named person, not only Sellbird's title matches, and let
   DNGun2's authority scoring rank them (it would have kept Admiral's EV lead).
3. For enterprise, test Hunter domain search (`HUNTER_API_KEY`) on the same 10 companies.

## Import into the local DNGun2 DB (2026-12-24)

- Backed up first: `data/dngun.sqlite3.bak-2026-12-24` on the owner's PC.
- Added 6 prospects (segment `INSURANCE`, added the same day; status `NEW`): Clearcover, Kin, Zego,
  Cuvva, Jerry, Openly. They skipped DNGun2 qualification (hypothesis, scoring).
- Posted 10 decision makers with EMAIL contact paths: 3 verified (confidence 95),
  7 risky/catch-all (confidence 40, `verified=false`). Nothing was sent.

## Authority scoring fix (2026-12-24)

The import showed founder titles always scoring 95 (first YAML rule won) and
"President and CFO" / "Founding partner" falling to the default 20. Fixed in
`authority_engine.py` + `authority_rules.yaml`: founder is a +15 bonus on a
function (capped at 95), the strongest matching role wins, and President (85),
CFO (45) and "founding partner" rules were added. Stored scores were
recalculated: Jerry CTO 95 -> 45, Jerry VP Operations 95 -> 70, Clearcover
President and CFO 20 -> 85, Openly founding partner 20 -> 95.
