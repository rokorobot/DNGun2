# DNGun 2

Internal prospect intelligence console. Scores outbound prospects from
manually captured signals, tracks campaign outcomes, and learns which
signals predict revenue. Single-operator, local-only — no auth, no
outreach automation. See [DNGunArchitecture.md](DNGunArchitecture.md)
for the full architecture and roadmap.

## Run locally

Backend (FastAPI + SQLite). The frontend proxy expects port **8001**:

```sh
pip install -r backend/requirements.txt
python -m uvicorn backend.app.main:app --reload --port 8001
```

Frontend (Next.js on http://127.0.0.1:3000):

```sh
cd frontend
npm install
npm run dev
```

The SQLite database is created at `data/dngun.sqlite3` (override with
the `DNGUN_DB_PATH` environment variable).

### Radar news sources

The Opportunity Radar tries the news sources in `news_sources` in
`backend/app/rules/radar.yaml`, in order:

1. **GDELT**: free, no key. It often answers HTTP 429 (rate limited).
   After a failure it is skipped for 10 minutes.
2. **NewsData.io**: set `NEWSDATA_API_KEY` to a key from
   [newsdata.io](https://newsdata.io). Without the key it is skipped. The
   free plan gives 200 requests a day with 10 articles each, covers only the
   last 48 hours, and delays articles by 12 hours, so scan daily. The radar
   searches headlines only (`q_in_title`), with domain keywords AND event
   words, within the free plan's 100-character limit. Its terms
   require the "Powered by NewsData.io API" attribution shown on the Radar
   page.

```powershell
setx NEWSDATA_API_KEY "your-key"   # Windows; then restart the backend
```

## Tests

```sh
python -m pytest backend/tests
```

## Seed sample data

```sh
python backend/scripts/seed_mvp0.py
```

## Maintenance

Recalculate stored decision-maker authority scores after changing
`backend/app/rules/authority_rules.yaml` or the matching logic
(scores are persisted at write time, so existing records go stale):

```sh
python backend/scripts/recalculate_authority.py
```

Updates only records whose score or rationale changed and reports the
count. Never runs automatically.

## Development notes

- Do **not** run `next build` while `next dev` is active in the same
  workspace — both write to `frontend/.next` and the dev server will
  start returning 500s. Restart `npm run dev` if this happens.
- The API has no authentication. Keep the backend bound to
  `127.0.0.1`; do not expose it on a network interface.
