# Crossword Analytics

Personal analytics pipeline for NYT Crossword solve history. Pulls solve-time, streak, and
assist-usage data from NYT's undocumented crossword-stats API, stores it in Supabase (Postgres),
and (eventually) surfaces it on a static dashboard. Sibling project to
[spelling-bee-analytics](https://github.com/tangrample/spelling-bee-analytics), which does the
same thing for Spelling Bee via a different data path (browser bookmarklet instead of an API).

## How it works

- `pull_history.py` fetches puzzle overview + solve-detail data from NYT's API (auth via a
  manually-extracted `NYT-S` session cookie), caches it in a local SQLite file
  (`crossword_history.db`, gitignored), and syncs the full dataset to Supabase.
- Supabase (`solves` table) is the durable, queryable store — the eventual dashboard reads from
  it directly via the public anon key (read-only; RLS blocks anon writes).
- A GitHub Actions workflow (`.github/workflows/daily-pull.yml`) runs the pull daily so new
  puzzles get synced automatically, no manual step required.

## Setup

**Environment variables** (see `pull_history.py --help` for flags):

- `NYT_S_TOKEN` — your NYT session cookie. Extract manually from a logged-in browser: DevTools →
  Network tab → find a request to a crossword-stats endpoint → copy the `NYT-S` cookie value.
  This is a session token, not a long-lived key — expect to re-extract it occasionally.
- `SUPABASE_SERVICE_ROLE_KEY` — from the Supabase dashboard (Settings → API Keys → Secret keys).
  Required for writes; without it, local runs still work but skip the Supabase sync.

**Local usage:**

```bash
export NYT_S_TOKEN='...'
export SUPABASE_SERVICE_ROLE_KEY='...'
python3 pull_history.py --start-date 2020-01-01   # full/backfill run
python3 pull_history.py                            # incremental, defaults to 2016-01-01..today
python3 pull_history.py --sync-only                 # no NYT call at all — just push local SQLite to Supabase
```

**GitHub Actions:** add `NYT_S_TOKEN` and `SUPABASE_SERVICE_ROLE_KEY` as repo secrets (Settings →
Secrets and variables → Actions), and the daily workflow will run automatically. It fetches only a
short trailing window each run (not the full history) and relies on Supabase's upsert for
idempotency — no SQLite is persisted between CI runs.

Auth failures (expired/invalid `NYT_S_TOKEN`) make the script exit non-zero with a distinct "AUTH
ERROR" message, so a failed scheduled run triggers GitHub's default workflow-failure email.

See `CLAUDE.md` for full project history, architecture decisions, and open items.
