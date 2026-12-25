# RobotStore.app: first full DNGun2 + Sellbird run (2026-12-24)

Offer `O-AFE5AC81A0` (RobotStore.app). Run on a copy of the owner's DB, then
swapped back (backup: `data/dngun.sqlite3.bak-2026-12-24-pre-robotstore`).

## 1. Discovery

- Radar scan failed: GDELT answered HTTP 429 from both the cloud sandbox and the
  owner's PC, even after waiting. External limit, not a DNGun2 bug.
- Substitute: 3 web searches for recent robotics funding/distribution news.
  7 companies with a dated, sourced event were added as prospects, each with one
  signal (source URL in the signal):

| Company | Segment | Signal | Fit | Decision |
|---|---|---|---|---|
| Coprod (coprod.ch) | ROBOTICS | $6M pre-seed, Nov 2026 | 83 | STRONG_FIT |
| RobotShop (robotshop.com) | ROBOTICS | AGIBOT NA distributor, Apr 2026 | 81 | STRONG_FIT |
| RoboStore (robostore.com) | ROBOTICS | Unitree US distributor, launched Robo Inc., Aug 2026 | 81 | STRONG_FIT |
| Trener Robotics (trener.ai) | ROBOTICS | $32M, Feb 2026 | 63 | POSSIBLE_FIT |
| RobCo (robco.de) | AUTOMATION | $100M Series C | 63 | POSSIBLE_FIT |
| Mecka (mecka.ai) | ROBOTICS | $126M Series C, Dec 2026 | 63 | POSSIBLE_FIT |
| Humanoid (thehumanoid.ai) | HUMANOIDS | $152M Series A, Jul 2026 | 45 | POSSIBLE_FIT |

## 2. Contacts (Sellbird)

- Buyer-role contacts at 2/7: Humanoid (Chief Growth & Revenue Officer 75,
  Chief Business Officer 65, both verified) and Trener (VP of Marketing 75,
  CTO & Co-Founder 45, both verified).
- RoboStore and RobotShop, the two best-fitting buyers, sit behind a bot check:
  Sellbird read nothing. They need a manual lookup or a paid people source.
- Mecka and Coprod name nobody on their sites. Humanoid's CEO and CSO emails
  were invalid on every pattern tried.
- RobCo: Sellbird took a German menu link ("Über Uns / Partner werden") for a
  person. It was posted, then deleted. Human review must catch these.

## 3. Hypotheses

A company-level hypothesis for all 7, and a contact-level one refining it for
Humanoid and Trener. All left as **DRAFT** for the owner's review. The
deterministic generator writes the same template for every company. The AI-assist
path is needed for company-specific reasoning.

## Fixes made during the run

- Adapter: added title variants ("VP of Marketing", "Chief Growth",
  "Chief Business/Revenue/Commercial Officer"). Before this, the Trener VP of
  Marketing and Humanoid's growth and business chiefs were dropped. Re-runs no
  longer duplicate decision makers.
- Authority rules: Chief Business/Commercial/Revenue Officer -> business
  development (65). Humanoid's CBO had scored 20.

## Follow-ups (not fixed)

1. ~~Offer fit rewards the word "robotics".~~ Fixed the same day: a match now
   needs every word of the offer signal's name. Refits: Coprod 83 -> 45,
   RobotShop/RoboStore 81 -> 51 (now top), seed rows 63 -> 33 WEAK_FIT.
   Fixed too: recalculating fits crashed (UNIQUE constraint) once fits existed.
2. ~~MVP-0 seed data~~ deleted from the owner's DB the same day: 25 "Seed Agency"
   prospects (cascading 121 signals, scores, fits, 25 sample outcomes), the
   "MVP 0 Seed Campaign" batch and its 2 evidence entries and 1 confidence update.
   Backup: `data/dngun.sqlite3.bak-2026-12-24-pre-cleanup`.
3. ~~Duplicate RobotStore.app offers~~: `O-086DC810E4` and `O-6B597E8B96` deleted
   (identical profiles, no hypotheses), `O-AFE5AC81A0` kept. `POST /offers` now
   rejects a second domain offer with the same name (409).
4. ~~GDELT access~~: NewsData.io fallback added (PR #5). On 2026-12-25 the matcher
   was tightened: "raises"/"funding" count as funding only with money or a round
   word, and generic keywords (`generic_keywords` in radar.yaml, e.g. "store")
   are neither searched nor enough for a match. On the same 10 live headlines:
   9 opportunities (6 junk) before, 3 real ones after.
5. Radar company-name guesses are weak ("None", or "Witness Exceptional Growth…
   LimX Dynamics"). The operator edits the name on accept.
