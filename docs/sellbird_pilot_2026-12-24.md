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

## Verdict

- Usable for startups and mid-size companies, as long as a verifier is added.
- Not usable for enterprise targets. 0/10. Those need a people source such as
  LinkedIn, Apollo or Hunter domain search, which Sellbird supports for a fee.
- The adapter is small. Companies go in through `state.add_company` plus the
  company -> contacts path, and results go out through DNGun2's existing
  endpoints. Tested against a copy of the DNGun2 DB: only `verified` contacts
  are posted, and DNGun2's authority engine scored them automatically (CMO -> 75).

## Next steps

1. Add a Reoon key (600 free checks/month) and re-run to measure real verification.
   Run it locally or anywhere port 25 is open, or rely on the API verifier.
2. Send DNGun2 *every* named person, not only Sellbird's title matches, and let
   DNGun2's authority scoring rank them (it would have kept Admiral's EV lead).
3. For enterprise, test Hunter domain search (`HUNTER_API_KEY`) on the same 10 companies.
