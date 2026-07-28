# Crossword Analytics — Project Notes

## Current State (as of 2026-07-28)
- **Supabase `solves` table created and populated — Supabase is now a real second copy of the
  data, not just a project shell.** Picked up the "Infra Status (2026-07-09)" thread below. Steps
  taken this session, in order:
  1. The Supabase project (`xyjrtgazonrdhbexktco`) had auto-paused from a couple weeks of
     disuse (free-tier behavior) — user restored it from the Supabase dashboard (Settings →
     General → Restore) after Claude's own restore attempt was declined; took ~2 min to come back
     to `ACTIVE_HEALTHY`.
  2. Ported `schema.sql`'s SQLite `solves` table to Postgres (same columns, `bigint`/`date`/
     `boolean`/`timestamptz` types instead of SQLite's loose typing) and applied it via the
     Supabase MCP's `apply_migration`. RLS is **enabled** with one policy: public `SELECT` for the
     `anon` role (so the future static dashboard can read live via the public anon/publishable
     key, per the "no Vercel" architecture decision below), and deliberately **no**
     insert/update/delete policy — writes only happen via the service_role key, which bypasses RLS
     entirely. `get_advisors` (security) came back clean (no lints) after this.
  3. **`pull_history.py` updated to sync to Supabase, keeping SQLite too** (user's explicit choice
     when asked — SQLite stays as local cache/dedup + informal backup, Supabase becomes the store
     the dashboard reads from). Added: `fetch_all_rows()` (reads the full local `solves` table,
     converting SQLite's 0/1 ints to real booleans for the 3 boolean columns) and
     `upsert_to_supabase()` (POSTs to Supabase's PostgREST endpoint in batches of 500 with
     `Prefer: resolution=merge-duplicates` — a true upsert keyed on `puzzle_id`, safe to re-run
     with the full dataset every time). Still stdlib-only (`urllib`), no pip installs. Normal runs
     now sync to Supabase automatically at the end (skippable with `--skip-supabase`) as long as
     `SUPABASE_SERVICE_ROLE_KEY` is set; if it's unset, sync is silently skipped with a stderr note
     rather than failing the whole run (so NYT-fetching still works standalone). `SUPABASE_URL`
     defaults to the real project URL (hardcoded, not secret — same posture as BeeBot's
     `NEXT_PUBLIC_SUPABASE_URL`); only the service_role key is treated as sensitive.
  4. **Backfill of all 3,476 existing local rows, done via a new `--sync-only` flag** (added
     specifically for this): skips the NYT-fetch step entirely (no `NYT_S_TOKEN` needed) and just
     pushes whatever's already in local SQLite up to Supabase. Needed because **the Claude sandbox's
     network proxy blocks Supabase's domain entirely** (confirmed via curl — `403 Forbidden`,
     `X-Proxy-Error: blocked-by-allowlist` — even BeeBot's own long-established Supabase project
     domain is blocked, so this isn't specific to the new project being unrecognized, it's a
     blanket restriction). First attempt at backfilling from the sandbox tried relaying raw SQL
     `INSERT` statements through the Supabase MCP's `execute_sql` tool, batched at 500 then 300
     then 150 rows — even 300-row batches exceeded the file-read tool's 25k-token cap, and doing 24
     small batches that way would've been extremely context-expensive for both sides. **Lesson:
     for any future bulk data load into Supabase from this sandbox, don't relay data through the
     model's own context via `execute_sql` — add a script flag and have the user run it locally
     instead**, same as this fix. User ran `python3 pull_history.py --sync-only` locally with
     `SUPABASE_SERVICE_ROLE_KEY` set (grabbed from Supabase dashboard → Settings → API Keys →
     Secret keys, a newer `sb_secret_...`-format key rather than the legacy JWT-style
     `service_role` key — both work). Verified after: Supabase and local SQLite both show 3,476
     total rows / 2,550 solved, 2017-01-01 to 2026-07-08 — exact match.
  5. One batch of 150 rows landed in Supabase directly via a hand-relayed `execute_sql` INSERT
     before the approach above was adopted — harmless, the `--sync-only` run re-upserted over it
     with identical data (same `ON CONFLICT` semantics either way).
  - **Stray file from mid-session troubleshooting:** `solves_export.json` (a ~1.5MB JSON dump of
    the local `solves` table, made while testing the backfill approaches above) got written into
    the project folder root and Claude's sandbox couldn't delete it (same delete-protection
    documented in BeeBot's CLAUDE.md). **Safe to delete** — not referenced by anything.
  - **Not yet done** (unchanged from 2026-07-09 except where noted above): GitHub repo creation
    (user-owned, not yet done), GitHub Actions workflow file for the daily scheduled pull, real
    dashboard build (still just mockups — see "Mockup Data Notes (2026-07-09)" and the "Further
    mockup iteration" / "Slide 2 simplified" entries below for the finalized design), GitHub Pages
    deploy. Branding (Gridly, tentative) still not locked in — see below, unchanged.

- **Local git repo initialized + GitHub Actions workflow written (same session, later).** Picked
  up the "GitHub repo creation" and "Actions workflow" items from directly above.
  1. **Auth-failure fast-fail added to `pull_history.py`**, closing the outstanding requirement
     from the 2026-07-08 planning notes ("pull script needs to fail loudly/distinctly on 401/403").
     New `NytAuthError` exception is raised (instead of the old log-and-continue behavior) when NYT
     returns 401/403 from either the overview or per-puzzle detail endpoint. `main()` is now
     wrapped so this exception prints a distinct `AUTH ERROR: ...` line and exits with code 2 — in
     CI this makes an expired `NYT_S_TOKEN` trigger GitHub's default workflow-failure email instead
     of the run silently completing having fetched nothing. Other (non-auth) HTTP errors keep the
     old log-and-skip behavior.
  2. **`.github/workflows/daily-pull.yml` added**: daily cron (11:00 UTC, arbitrary — easy to
     change) plus `workflow_dispatch` for manual test runs. Deliberately does **not** persist
     SQLite between CI runs — each run just pulls a rolling 7-day trailing window (safety margin
     over "just yesterday" in case a prior run was skipped) and syncs straight to Supabase, relying
     on Supabase being the durable store and `upsert_to_supabase`'s idempotency. No pip installs
     (stdlib-only), so the workflow only needs `actions/setup-python`, no `requirements.txt`.
  3. Added `.gitignore` (excludes `crossword_history.db` — intentionally never committed, it's a
     personal local cache/backup, not meant to be under version control — plus the stray
     `solves_export.json` and `__pycache__/`) and a short `README.md` (setup steps, env vars, local
     usage, what the Actions workflow does).
  4. **`git init`'d directly in the project folder from the sandbox**, using the same
     `GIT_INDEX_FILE=/tmp/...` workaround documented in BeeBot's CLAUDE.md ("Agent sandbox + git")
     to route around the delete-protection that blocks git's own lock/tmp-file cleanup. Same
     symptom hit here too: after the commit, plain `git status`/`git diff HEAD` showed all 6
     committed files as "deleted"/"untracked" — confirmed via `git show HEAD:<path>` diffed against
     the on-disk file (byte-for-byte match for `pull_history.py`, `README.md`, `.gitignore`) that
     this is the same phantom-stale-index artifact, not a real problem. One commit exists locally
     (`341bc58`, 6 files: `.github/workflows/daily-pull.yml`, `.gitignore`, `CLAUDE.md`,
     `README.md`, `pull_history.py`, `schema.sql`) — **not yet pushed anywhere**, since the sandbox
     has no GitHub credentials (same constraint as BeeBot).
  - **Still to do, from the user's own machine** (sandbox cannot do any of this — no GitHub
    credentials available to it): create a new GitHub repo (empty, no README/gitignore template —
    this local repo already has both) under the user's account, e.g. `tangrample/crossword-analytics`;
    add `NYT_S_TOKEN` and `SUPABASE_SERVICE_ROLE_KEY` as repo secrets (Settings → Secrets and
    variables → Actions) so the workflow can authenticate; then from Terminal in
    `~/Desktop/AI-projects/crossword-analytics`: `git remote add origin <repo-url>` and
    `git push -u origin main`. After the first push, worth doing one manual "Run workflow" from the
    Actions tab to confirm the daily pull actually succeeds end-to-end before trusting the schedule.
  - Also still outstanding, unchanged: real dashboard build, GitHub Pages deploy, branding
    (Gridly, tentative) not locked in.

## Branding (tentative as of 2026-07-09 — NOT locked in)
Leading candidate: **Gridly**, with a friendly personified grid-square mascot (same spirit as
Spelling Bee's BeeBot bee icon), not a literal crossword-grid pattern or a trophy/star motif.
Rejected "CrossBot" — that name collides with NYT's own Crossplay tool. User explicitly said
(2026-07-09, after Gridly was proposed) that it is **not locked in** and they want to keep
mulling it over — do not treat Gridly as final. Revisit and confirm before it gets used anywhere
user-facing (dashboard title, favicon, repo name). The push to decide branding early at all
(rather than final wording) was deliberate, per user request, to avoid the multi-week branding
delay that happened on the Spelling Bee project (where favicon/title/disclaimer weren't done
until well after the cloud pipeline was live) — that goal is still achieved by having a
placeholder direction locked (grid-square mascot, not grid-pattern/trophy) even with the exact
name still open.

## Infra Status (2026-07-09)
- **Supabase project created:** name `crossword-analytics` (neutral/technical name, deliberately
  not the tentative "Gridly" brand name — easy to rename cosmetically later without touching the
  underlying project). Project ref `xyjrtgazonrdhbexktco`, org `tangrample's Org`
  (`yamsuchaakadwoosqoag` — same org as BeeBot's Supabase project), region `us-east-1` (matches
  BeeBot's region), free tier ($0/month). Created via the Supabase MCP connector (user connected
  it this session) rather than the Supabase web dashboard.
- **Not yet done:** schema/table creation in the new project (next step — port `schema.sql`'s
  `solves` table), `pull_history.py` migration to write to Supabase, GitHub repo creation (user
  will do this from their own machine — no GitHub connector available, and the sandbox has no
  GitHub credentials per the same constraint documented in the Spelling Bee project's CLAUDE.md),
  GitHub Actions workflow file, dashboard build, GitHub Pages deploy.
- **Decisions made for the pipeline (2026-07-09, before pausing for the day):** scheduled pull
  runs **daily** via GitHub Actions (not twice-daily or manual-only). Token-expiry / auth-failure
  alerting relies on **GitHub's default failure email** to the repo owner — no custom staleness
  badge on the dashboard, at least for now. Still true from the July 8 session: the pull script
  needs to fail loudly/distinctly on 401/403 rather than silently logging and skipping like
  today's `pull_history.py` does.

## What This Is
A personal analytics dashboard for NYT Crossword solve history, in the same spirit as the
Spelling Bee analytics project (`~/Desktop/AI-projects/spelling-bee-analytics/`). Solves happen
almost exclusively in the NYT Games app (not browser), so unlike Spelling Bee this project can't
rely on a bookmarklet reading page JS state — data has to come from NYT's account-sync backend
instead.

## Origin / Context
Spun out of a conversation in the Spelling Bee analytics project (July 8, 2026) about whether
personal game data could be pulled from the NYT Games app rather than the browser. Research found
no viable path for Spelling Bee (native app is a black box, no code injection possible), but
surfaced a much more promising path for Crossword specifically — see below.

## The Approach: Scraping NYT's Undocumented Crossword Stats API
Validated via an existing open-source project: [kesyog/crossword](https://github.com/kesyog/crossword)
("Scraping personal New York Times crossword stats"). Key points confirmed from that repo's README:

- **Why this works for crossword but not Spelling Bee:** NYT Crossword stats are fetched by the
  official website via undocumented-but-public REST APIs, authenticated with a session cookie
  (not device/app-specific). Since NYT Games syncs progress across devices to your account, app
  solves should land in the same backend the website reads from — meaning a script can pull your
  full history without you doing anything at solve time (no daily bookmarklet-equivalent needed).
- **Auth:** a cookie named `NYT-S`. Extract it manually via browser dev tools:
  1. Open Dev Tools → Network tab
  2. Navigate to `https://www.nytimes.com/crosswords`
  3. Find a request for a stats-related JSON file (e.g. `progress.json`, `mini-stats.json`,
     `stats-and-streaks.json`)
  4. In that request's cookies, copy the `NYT-S` value — that's the token
  - This is a session token, not a long-lived API key — likely needs periodic manual
    re-extraction (exact lifespan unconfirmed, could be weeks). Requires an active NYT
    Games/Crossword subscription.
- **Endpoint 1 — list puzzle IDs for a date range:**
  ```
  curl 'https://www.nytimes.com/svc/crosswords/v3/puzzles.json?publish_type=daily&sort_order=asc&sort_by=print_date&date_start={start_date}&date_end={end_date}' \
    -H 'accept: application/json' \
    --cookie 'NYT-S={token}'
  ```
  (dates in `YYYY-MM-DD`; response capped at 100 puzzles per call, paginate with sequential date
  ranges — no `limit` param needed if ranges are kept ≤100 days)
  - CORRECTED (2026-07-08): the original kesyog README shows this endpoint with a numeric ID
    (`36569100`) in the path and no cookie. Tested against this project's real account — that
    numeric-ID path returns a real 500 from NYT's backend. A separate, actively maintained fork
    (mattdodge/nyt-crossword-stats) uses the path with no numeric ID and passes the `NYT-S` cookie
    on this call too. That version works and is what's documented above.
- **Endpoint 2 — solve stats for a given puzzle ID:**
  ```
  curl 'https://www.nytimes.com/svc/crosswords/v6/game/{id}.json' -H 'accept: application/json' --cookie 'NYT-S={token}'
  ```
  Relevant response fields: `calcs` (`secondsSpentSolving`, `percentFilled`, `solved`) and
  `firsts` (`opened`, `solved` — unix timestamps). Confirmed working against this account's data.
  - CONFIRMED (2026-07-08): `firsts` also includes `checked` and `revealed` timestamps when those
    assists were used (absent otherwise). This is how "check"/"reveal" usage is tracked — no
    separate assist-count field exists. Verified against puzzle 24019 (no gold star in overview,
    `firsts.checked`/`firsts.revealed` both present, matching a non-clean solve).
- **Rate limiting etiquette:** kesyog's script defaults to 5 req/sec against NYT's servers, with
  local caching so repeat runs don't re-fetch already-known puzzles. Worth following the same
  pattern to avoid hammering NYT's backend.

## Data Granularity — Important Difference from Spelling Bee
This API gives **solve-time / streak / assist-usage** data only — no per-clue or per-word detail
(crosswords don't have a "words found" concept the way Spelling Bee does). So the dashboard shape
is different: think "average solve time trend by day of week," "streak history," "assist usage
over time," "hardest days of the week," not vocabulary/word-level analytics.

## Caveats
- Fully undocumented/unofficial NYT API — could change or break without notice.
- Requires an active NYT Games/Crossword subscription (the API calls require it).
- Token is manually extracted from a logged-in browser session; no confirmed automated refresh
  path yet. If this becomes a maintenance annoyance, worth investigating whether the token can be
  refreshed programmatically (unconfirmed — not looked into yet).
- CONFIRMED (2026-07-08): app-based solves do populate this backend. Puzzle 24020 (print_date
  2026-06-01, a Monday solved in the NYT Games app) returned real solve stats
  (`secondsSpentSolving: 267`, `solved: true`) via the API. Cross-device sync works as expected —
  no separate app-side data source needed.

## Status
**Backfill complete.** Pull script and SQLite storage are built (`pull_history.py`, `schema.sql`,
both in project root). Full backfill (including assist data) finished 2026-07-08: 3,476 total
rows / 2,558 solved, spanning 2017-01-01 to 2026-07-08 (user only solved systematically from Oct
2019 on — earlier rows will be sparse; filter with `print_date >= '2019-10-01'` at query time
rather than re-fetching a narrower range). Day-of-week average solve times sanity-checked and look
correct (Monday ~6.5 min ramping to Sunday ~34 min). All 3,476 rows now have `used_assist`
populated (verified via query 2026-07-08).

## Storage / Script Details
- `schema.sql`: single `solves` table (~20 columns), one row per daily puzzle. See file for full
  column list — combines overview fields (author, print_date, star, etc.) with solve-detail fields
  (seconds_spent_solving, opened/solved/checked/revealed timestamps).
- `pull_history.py`: stdlib-only Python script (no pip installs needed). Reads `NYT-S` token from
  `NYT_S_TOKEN` env var, paginates puzzles.json in 100-day chunks, rate-limits detail calls to
  5 req/sec (`--rate-limit` to override), caches into SQLite so re-runs are incremental, and
  self-migrates the schema (`migrate_schema()`) so old databases pick up new columns without
  losing already-fetched data. Usage:
  ```
  export NYT_S_TOKEN='...'
  python3 pull_history.py --start-date 2017-01-01
  ```
- Deliberately excluded: per-cell/per-letter timestamp data (`board.cells` in the game-detail
  response) — much higher granularity than needed for the planned analytics, would need its own
  table. Can revisit if a future analysis needs within-puzzle fill-progress detail.

## Suggested Next Steps
1. ~~Extract `NYT-S` token, confirm both endpoints work including app-based solves.~~ **Done 2026-07-08.**
2. ~~Decide on storage (SQLite) and build the pull script.~~ **Done 2026-07-08.**
3. ~~Run initial backfill, including assist data.~~ **Done 2026-07-08** (3,476 rows, 2,558 solved,
   all rows have `used_assist` populated).
4. Dashboard design session (2026-07-08): landed on 4 slides — Overview, Solve time trend,
   Day-of-week breakdown, Streak/calendar history (assist usage deferred to a later slide/pass).
   Filtered to `solved=1` only (verified all 918 unsolved rows predate 2019-10-01 with no
   `opened_ts` — i.e. puzzles never opened, not abandoned attempts — so post-2019-10-01 solve rate
   is genuinely 100% and there's no real "solved vs. all attempts" distinction to design around).
5. **Architecture pivot (2026-07-08):** originally planned as a static self-contained HTML file
   regenerated locally, matching the SQLite-only storage above. Revisited after clarifying the
   actual constraint from the Spelling Bee project: the point of that project's cloud pipeline
   isn't multi-device sync (Mac was always secondary/backwards-compat) — it's being able to manage
   everything from iPhone without touching the Mac. Same requirement applies here, so this project
   is moving to the same Supabase + Vercel pattern instead of local SQLite + static HTML.
   - **Decided:** same Supabase org as Spelling Bee, new separate project (not reusing SB's
     project/tables). New GitHub repo for crossword-analytics — user is setting that up themselves
     (not yet created as of 2026-07-08).
   - **Known hard constraint:** the `NYT-S` token still requires browser dev tools to extract
     (inspecting a network request's cookies), which iOS Safari doesn't expose without a
     Mac-tethered Web Inspector session. So even in the fully cloud-hosted version, token refresh
     specifically will still need an occasional Mac check-in — decided to accept this rather than
     chase a phone-only extraction method. Scheduled daily pull should fail loudly/distinctly on
     auth errors (401/403) so an expired token is obvious, rather than the current behavior in
     `pull_history.py` where fetch failures are logged as warnings and skipped silently.
   - **Revised (2026-07-08): no Vercel.** Walked through why Spelling Bee needs Vercel specifically
     — it's not the interactivity (plain client-side JS gives that too) or the live-data freshness
     (Supabase's anon key + RLS supports direct client-side reads), it's that the bookmarklet's
     *write* path needs a server to hold `SUPABASE_SERVICE_ROLE_KEY` secret, since a browser can't
     safely hold that secret itself. Crossword's write path is a scheduled backend job (the pull
     script), not a client-side bookmarklet, so it can hold the service-role key itself server-side
     — no client-side write to protect, so no server route needed. Decided: **Supabase (storage)
     + GitHub Pages (static dashboard, reading live from Supabase via the public anon key) + a
     scheduled backend job for the pull script.** Analogous in spirit to kesyog/crossword's
     GCS-bucket + Cloud Run pattern (cloud storage + scheduled job + static hosted output, no local
     machine dependency) but keeps a real live-queryable Postgres DB instead of a flat CSV, and the
     dashboard queries live at view-time instead of being a frozen pre-rendered image.
   - **Not yet started:** Supabase project creation, GitHub repo (user-owned), migrating
     `pull_history.py` to write to Supabase instead of/alongside local SQLite, dashboard static site
     build, GitHub Pages deployment, scheduled task wiring. Explicitly paused before any of this was
     built — resume once the GitHub repo exists.
6. **Dashboard mockup + metric definitions (2026-07-08):** built a visual mockup (4-slide carousel
   matching Spelling Bee's style) with placeholder data to review layout before building for real.
   User feedback led to real data investigation that changed several metric definitions:
   - **Streak definition confirmed against NYT's own app:** a day counts toward the streak only if
     that day's puzzle (`print_date`) was solved with a gold star (`star='gold'`). Gold star in this
     account's data is binary (`gold`/`null`, `'silver'` never observed) and already encodes both
     "no assist used" (`used_assist=0` for every gold row) *and* NYT's own timing/grace-period rule
     — verified empirically: every gold-star row has `solved_ts` within 1 calendar day of
     `print_date` (consistent with the ~3am ET next-day grace period), while 430 rows solved >2 days
     late are never gold. So `star='gold'` alone is sufficient; no separate timing filter needed.
   - **Critical fix: streak must be indexed by `print_date` (which day's puzzle), not by
     `solved_ts`'s calendar date (when you happened to sit down and solve it).** First attempt
     indexed by solved-date and got nonsense results (longest streak 24 days, current streak 0).
     Recomputed indexed by print_date and got **current streak 32 days (as of 2026-07-08), longest
     streak 392 days (2023-03-11 to 2024-04-05)** — user confirmed both numbers match what the NYT
     app itself shows, so this definition is validated as correct.
   - **Real daily-solving history starts 2020-05-30** (from `solved_ts`), not 2019 as the earlier
     "backfill complete" note assumed from `print_date` coverage — pre-2020 puzzles in the DB were
     solved retroactively/out of order (confirmed: no single-day binge, steady ~20-25 distinct
     solve-days/month throughout, so it wasn't one big catch-up session, just background archive
     clearing alongside the daily habit). Any "solving since X" framing on the dashboard should use
     this date, and should not describe unsolved/never-opened puzzles as "attempts" — user does not
     consider open-but-unfinished a stat worth tracking at all.
   - **Streak-breaker analysis (replaces the vague "streak calendar heatmap" mockup slide):** using
     the print_date-indexed gold-star streak, breaks by weekday (2020-05-30 to today) are heavily
     concentrated on **Saturday (32) and Thursday (30)**, then Friday (20) and Sunday (21), Wednesday
     (14), Tuesday (8), and almost never Monday (1). Planned as the redesigned slide 4: "which day
     tends to break your streak" bar chart, replacing the original calendar-heatmap concept which
     the user found uninterpretable once streak counting was disputed.
   - **Mockup chart bug (not yet fixed):** the solve-time trend line's shape looked inconsistent
     across the 3mo/1yr/all range toggle, and had no x-axis date labels — an artifact of the mockup's
     synthetic index-sliced data + per-range auto-scaling, not a data issue. Needs fixing in the real
     build: anchor x-axis to actual dates, add date labels, make zoom-in windows visually consistent.
   - **Decided (2026-07-08): slides 2 (solve-time trend) and 3 (day-of-week breakdown) are
     gold-star-only** (`star='gold'`), same filter as the streak. This was also the cleanest fix for
     the backlog-solve question — since gold star already requires solving within ~1 day of
     `print_date` (verified above), filtering to gold star automatically excludes every
     retrospective/backlog solve from the timing averages with no separate filter needed.
8. **NYT app stats screen (reference screenshot, 2026-07-08):** user's own app shows Puzzles
   Solved / Solve Rate / Current Streak / Longest Streak as a header stat row, plus a "Solve time
   distribution" day-of-week chart with an **Average / This Week / Best** toggle. Confirmed our
   streak numbers exactly match the app's (32 current, 392 longest). One small discrepancy: app
   shows 2,560 puzzles solved vs. our 2,558 — likely just the last day or two not yet pulled: worth
   a quick recheck before finalizing the "total solved" stat, not urgent.
   - **Slide 3 redesigned around this pattern:** adopting the same Average / This Week / Best
     3-way toggle (all gold-star-only, per decision above), with **Best also showing the puzzle
     date** for each weekday's fastest solve, per user request — the app doesn't show dates, this
     is an addition.
   - **Real numbers computed 2026-07-08:**
     - *Average*: Mon 5.7m, Tue 7.9m, Wed 11.0m, Thu 17.4m, Fri 18.7m, Sat 25.2m, Sun 31.4m (250–308
       gold-star samples per weekday).
     - *Best*: Mon 2:49 (2026-05-18), Tue 3:50 (2026-02-17), Wed 3:41 (2023-08-30), Thu 6:22
       (2026-04-09), Fri 7:34 (2023-06-02), Sat 7:18 (2026-02-14), Sun 13:16 (2026-03-08).
     - *This week*: only Mon–Wed of the current week have happened so far, and **all three have
       `seconds_spent_solving = NULL` despite being gold-star/solved** — the 8 most recent gold rows
       (2026-07-01 through today) all share this gap, fetched in the same 2026-07-08 backfill run.
       Looks like NYT's detail endpoint not yet returning solve-time data for very recent puzzles
       (a lag on their end), not a pull-script bug — everything older is populated normally. Dashboard
       should render these as blank/pending (same visual treatment the NYT app itself uses for
       not-yet-reached days), and a future pull re-run should backfill them once NYT's data catches up.
7. **New scope, explicitly deferred until metrics are finalized:** user is interested in whether/how
   to capture user-generated content into the DB — e.g. interesting words, clues, themes from
   puzzles — and surface some of that on the dashboard. Not designed yet; revisit after the core
   metrics (above) are settled.
9. **Further mockup iteration (2026-07-08), after the NYT screenshot round above:**
   - **Slide 4 replaced again:** the "streak breakers by weekday" bar chart (break counts) was
     swapped for **longest streak by weekday** — the longest run of *consecutive occurrences of that
     one weekday* solved gold, e.g. "how many Sundays in a row have you never missed." User found
     this easier to grasp. Real numbers: Monday 194 weeks (2022-10-24 to 2026-07-06, still running),
     Tuesday 178, Wednesday 117, Friday 117, Thursday 78, Sunday 68, Saturday 65 — Monday/Tuesday
     are almost never missed, Saturday/Sunday are where gaps show up.
   - **Slide 2 (solve-time trend) redesigned as small multiples:** a single 7-line chart was ruled
     out (Monday ~5-6min vs. Sunday ~30min on a shared axis would flatten most days). Instead: 7
     compact sparklines stacked vertically, one per weekday, each on its own scale, monthly-average
     gold-star solves since May 2020. All 7 show the same improvement-over-time story (e.g. Monday
     ~18min in mid-2020 down to ~4-6min now; Sunday ~60min down to ~24-30min).
   - **Sparkline endpoint label iterated twice:** first pass put "latest value" in a separate column
     to the right of each sparkline — user correctly read this as looking like a headline average
     for the whole line, and asked why it didn't match the true all-time average shown on slide 3
     (it's just the most recent month's value, not an average of monthly averages, and not the same
     stat as slide 3's all-time per-solve average). Second pass moved the value inline: a dot marks
     the last point on the line itself, with the value text sitting just past the dot, plus a
     one-line legend under the slide title ("Line is the monthly average; dot is the most recent
     month") instead of a per-row label. User said to roll with this for now but wasn't fully
     satisfied — **worth revisiting the sparkline-label layout again before final build.**
   - **Slide 3 renamed** to "Solve time by day of week" (from "Day of week"). Dates in the Best view
     now always include the year, shown as a small muted pill next to the time instead of inline
     text, for clearer visual separation from the time value itself.
   - **Format decision (2026-07-08): all solve times display as `mm:ss`** (e.g. `5:42`, `31:24`),
     matching NYT's own display convention, instead of decimal minutes (`5.7m`). Applies everywhere
     a solve time is shown — overview, day-of-week averages, best times, sparkline endpoint labels.
     Not yet re-rendered in the mockup as of this note; apply when building the real version.
   - **Overview stat swap (2026-07-08): "Solve rate" → "Gold star rate."** Solve rate was always
     going to read 100% (see point 4) and say nothing. Gold star rate = gold-star solves ÷ puzzles
     since the real habit start date (`print_date >= 2020-05-30`) = **1,974 / 2,231 = 88.5%**. Since
     every puzzle in that range was solved, gold ÷ all-puzzles-since and gold ÷ solved-since are the
     same number — no ambiguity about which denominator to use.
10. **Slide 2 simplified to yearly averages + best-time stars (2026-07-08), final pass of the day:**
    monthly-granularity sparklines (point 9) were still noisy and the endpoint-label problem was
    never fully resolved. Replaced with one point per year (2020–2026, 7 points) per weekday —
    much calmer line, same 7-small-multiples layout. Added amber star markers above whichever
    year(s) produced one of that weekday's **top-3 fastest gold-star solves**, stacking multiple
    stars when more than one top-3 finish lands in the same year (Sunday: all 3 in 2026; Monday:
    2 in 2024 + 1 in 2026). No exact times shown on this slide by design — that detail lives on
    slide 3's Best view instead. Per-row numeric endpoint label was dropped in this pass (not just
    relabeled) since yearly granularity reads fine without it and the label kept causing confusion
    across iterations.
    - Real top-3 years by weekday: Monday {2026:1, 2024:2}, Tuesday {2026:1, 2023:1, 2024:1},
      Wednesday {2023:1, 2024:2}, Thursday {2026:1, 2025:1, 2024:1}, Friday {2023:1, 2026:2},
      Saturday {2026:2, 2025:1}, Sunday {2026:3}.
    - Observation worth double-checking later: most weekdays' best times cluster in 2023–2026, not
      2020 when the habit started — consistent with the overall improvement trend, not flagged as
      a data-quality concern, just worth a sanity glance once the real dashboard is built.
    - **This is the current design as of end of day 2026-07-08.** Session paused here — resume
      dashboard design/build next session. Nothing built yet beyond mockups; still need to revisit
      the format decision (`mm:ss`, point 9) actually applied to a mockup, and decide if slide 2's
      dropped numeric labels should come back in some form.

## Mockup Data Notes (2026-07-09)
- Built an inline widget mockup (via the visualize tool, not a saved file) matching the Spelling Bee
  dashboard's card style: uppercase slide labels on top, muted insight/footnote text on bottom,
  teal (#1D9E75) accent, pill range-toggles, widening-dot carousel nav.
- **Real current-streak-by-weekday numbers computed 2026-07-09** (previously only "longest ever" was
  computed, on 2026-07-08 — the "current" values shown in an earlier mockup pass were invented
  placeholders, not real, and were wrong as a result): indexed by `print_date`, `star='gold'`,
  since 2020-05-30. Current: Mon 194 (still running — same as its longest-ever, no break yet),
  Tue 9, Wed 64, Thu 63, Fri 55, Sat 4, Sun 46. Longest-ever (from 2026-07-08, unchanged): Mon 194,
  Tue 178, Wed 117, Thu 78, Fri 117, Sat 65, Sun 68.
- **Lesson:** don't invent placeholder numbers for stats that are cheap to actually query against
  `crossword_history.db` — the DB is sitting right there locally. Reserve genuine placeholders for
  values that require data not yet pulled (e.g. slide 2's yearly solve-time averages, which haven't
  been computed per-year yet, only all-time per CLAUDE.md's existing numbers).
- **Puzzle count denominator bug caught 2026-07-09:** overview slide's "Puzzles solved" stat had
  briefly shown 2,558 (the full 2017–2026 backfill total) right next to a "since 2020-05-30" framing
  — inconsistent, since 2,558 isn't scoped to that window. Correct number for the since-2020-05-30
  window is **2,231** (matches the gold-star-rate denominator already in use, and matches actual
  elapsed days in that window since every puzzle in it was solved).
- Other mockup decisions from this pass: dropped all per-slide taglines except the trend slide's
  (kept short, trophy badge inline via `vertical-align:middle`, not flexbox-centered); consolidated
  remaining context into one shared footnote below the carousel covering date-scope + data-freshness;
  renamed "This week" to "Latest week" and pointed it at the most recently *completed* week instead
  of the in-progress one (avoids the "pending" data-lag display entirely); trend-slide top-3-fastest
  markers are small solid-gold circular badges with a white trophy glyph (Tabler outline icon only,
  no filled variant available), clustered horizontally with slight overlap when a weekday has more
  than one top-3 finish in the same year, positioned above the line so they don't obscure the point.

## Related Project
See `~/Desktop/AI-projects/spelling-bee-analytics/CLAUDE.md` for the sibling project this was
spun out of — same cloud pipeline pattern now shared by both (local pull script → Supabase →
Next.js/Vercel dashboard), though the data pipeline here will look different given the app-only /
API-scraping constraint above (no bookmarklet — a scheduled server-side pull instead).
