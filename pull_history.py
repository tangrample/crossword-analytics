#!/usr/bin/env python3
"""
Pull NYT Crossword solve history into a local SQLite database, and sync it to
the crossword-analytics Supabase project (the store the real dashboard reads from).

Usage:
    export NYT_S_TOKEN='...'                 # your NYT-S cookie value, extracted from browser dev tools
    export SUPABASE_SERVICE_ROLE_KEY='...'   # Supabase dashboard -> Settings -> API Keys -> Secret keys
    python3 pull_history.py                              # incremental: resumes from Supabase's latest print_date
    python3 pull_history.py --start-date 2016-01-01       # explicit full historical pull

Re-running is safe and cheap: puzzles already in the local SQLite database are skipped
(cache), so only new/unknown puzzles get fetched from NYT's servers. If --start-date is
omitted, it's auto-detected from Supabase's latest stored print_date (minus a small safety
margin) so a scheduled run always bridges the gap since the last successful sync instead of
using a fixed trailing window that can leave a permanent hole if a run is missed or delayed.
After the NYT fetch step, the *entire* local solves table is synced up to Supabase in batches
(a real upsert keyed on puzzle_id, so this is idempotent regardless of what Supabase already
has) unless SUPABASE_SERVICE_ROLE_KEY is unset or --skip-supabase is passed.

Only uses the Python standard library (urllib, sqlite3, argparse) so there's nothing to
pip install.
"""
import argparse
import datetime
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

class NytAuthError(RuntimeError):
    """Raised when NYT responds with 401/403 — the NYT_S_TOKEN cookie is missing,
    expired, or invalid. Distinct from other HTTPErrors (which are logged and
    skipped as transient) so main() can fail loudly and distinctly: in CI this
    should exit non-zero so GitHub's default workflow-failure email fires,
    rather than the run silently completing having fetched nothing."""


API_ROOT = "https://www.nytimes.com/svc/crosswords"
PUZZLES_URL = f"{API_ROOT}/v3/puzzles.json"
GAME_URL_TMPL = f"{API_ROOT}/v6/game/{{puzzle_id}}.json"

# Project URL isn't secret (same posture as BeeBot's NEXT_PUBLIC_SUPABASE_URL) — the
# service_role key supplied via env var is what actually authorizes writes.
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://xyjrtgazonrdhbexktco.supabase.co")
SUPABASE_SOLVES_ENDPOINT = f"{SUPABASE_URL}/rest/v1/solves"

DATE_FORMAT = "%Y-%m-%d"
DEFAULT_RATE_LIMIT = 5  # requests per second, matches kesyog/crossword's etiquette default
BATCH_DAYS = 100        # puzzles.json response is capped at 100 results per call
SUPABASE_BATCH_SIZE = 500  # rows per upsert request
CATCHUP_SAFETY_DAYS = 3  # overlap subtracted from Supabase's last-known date, in case of edge lag
FALLBACK_LOOKBACK_DAYS = 30  # used only if Supabase's latest date can't be determined at all

SOLVES_COLUMNS = [
    "puzzle_id", "print_date", "day_of_week", "publish_type", "author", "editor", "title",
    "format_type", "percent_filled", "solved", "star",
    "seconds_spent_solving", "detail_percent_filled", "detail_solved",
    "opened_ts", "solved_ts", "checked_ts", "revealed_ts", "used_assist",
]
BOOLEAN_COLUMNS = {"solved", "detail_solved", "used_assist"}


def make_request(url, cookie):
    req = urllib.request.Request(
        url,
        headers={
            "accept": "application/json",
            "user-agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
            ),
            "cookie": f"NYT-S={cookie}",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def daterange_chunks(start_date, end_date, chunk_days=BATCH_DAYS):
    """Yield (chunk_start, chunk_end) date pairs covering [start_date, end_date]."""
    current = start_date
    while current <= end_date:
        chunk_end = min(current + datetime.timedelta(days=chunk_days - 1), end_date)
        yield current, chunk_end
        current = chunk_end + datetime.timedelta(days=1)


def fetch_puzzle_overview(cookie, start_date, end_date, publish_type="daily"):
    all_results = []
    for chunk_start, chunk_end in daterange_chunks(start_date, end_date):
        params = {
            "publish_type": publish_type,
            "sort_order": "asc",
            "sort_by": "print_date",
            "date_start": chunk_start.strftime(DATE_FORMAT),
            "date_end": chunk_end.strftime(DATE_FORMAT),
        }
        url = f"{PUZZLES_URL}?{urllib.parse.urlencode(params)}"
        try:
            data = make_request(url, cookie)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise NytAuthError(
                    f"NYT rejected the request with HTTP {e.code} while fetching overview "
                    f"{chunk_start}..{chunk_end} — NYT_S_TOKEN is likely missing/expired. "
                    "Re-extract it from a logged-in browser session (see CLAUDE.md)."
                ) from e
            print(f"  ! HTTP {e.code} fetching overview {chunk_start}..{chunk_end}: {e.read()[:200]}", file=sys.stderr)
            continue
        results = data.get("results", [])
        print(f"  {chunk_start} .. {chunk_end}: {len(results)} puzzles")
        all_results.extend(results)
    return all_results


def fetch_game_detail(cookie, puzzle_id):
    url = GAME_URL_TMPL.format(puzzle_id=puzzle_id)
    return make_request(url, cookie)


def get_known_puzzle_ids(conn):
    """Puzzles we can skip re-fetching: only rows already carrying assist data
    (used_assist IS NOT NULL) are treated as fully cached. Rows written by an older
    version of this script (before assist tracking was added) will have NULL there
    and get their detail re-fetched so assist fields get backfilled."""
    cur = conn.execute("SELECT puzzle_id FROM solves WHERE used_assist IS NOT NULL")
    return {row[0] for row in cur.fetchall()}


def migrate_schema(conn):
    """Add any columns that don't exist yet in an existing database, so re-running
    against an older database picks up new fields without losing already-fetched data."""
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(solves)").fetchall()}
    new_cols = {
        "checked_ts": "INTEGER",
        "revealed_ts": "INTEGER",
        "used_assist": "INTEGER",
    }
    for col, col_type in new_cols.items():
        if col not in existing_cols:
            print(f"Migrating: adding column {col} to solves table")
            conn.execute(f"ALTER TABLE solves ADD COLUMN {col} {col_type}")
    conn.commit()


def upsert_row(conn, overview, detail):
    calcs = detail.get("calcs", {})
    firsts = detail.get("firsts", {})
    print_date = overview["print_date"]
    day_of_week = datetime.datetime.strptime(print_date, DATE_FORMAT).strftime("%A")

    checked_ts = firsts.get("checked")
    revealed_ts = firsts.get("revealed")
    used_assist = int(bool(checked_ts or revealed_ts))

    conn.execute(
        """
        INSERT INTO solves (
            puzzle_id, print_date, day_of_week, publish_type, author, editor, title,
            format_type, percent_filled, solved, star,
            seconds_spent_solving, detail_percent_filled, detail_solved,
            opened_ts, solved_ts, checked_ts, revealed_ts, used_assist, fetched_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(puzzle_id) DO UPDATE SET
            seconds_spent_solving=excluded.seconds_spent_solving,
            detail_percent_filled=excluded.detail_percent_filled,
            detail_solved=excluded.detail_solved,
            opened_ts=excluded.opened_ts,
            solved_ts=excluded.solved_ts,
            checked_ts=excluded.checked_ts,
            revealed_ts=excluded.revealed_ts,
            used_assist=excluded.used_assist,
            fetched_at=excluded.fetched_at
        """,
        (
            overview["puzzle_id"],
            print_date,
            day_of_week,
            overview.get("publish_type"),
            overview.get("author"),
            overview.get("editor"),
            overview.get("title"),
            overview.get("format_type"),
            overview.get("percent_filled"),
            int(bool(overview.get("solved"))),
            overview.get("star"),
            calcs.get("secondsSpentSolving"),
            calcs.get("percentFilled"),
            int(bool(calcs.get("solved"))),
            firsts.get("opened"),
            firsts.get("solved"),
            checked_ts,
            revealed_ts,
            used_assist,
            datetime.datetime.now().isoformat(timespec="seconds"),
        ),
    )


def fetch_all_rows(conn):
    """Read every row currently in the local SQLite solves table, as a list of dicts
    keyed by SOLVES_COLUMNS, with SQLite's 0/1 integers converted to real booleans
    for the Postgres columns that expect them. fetched_at is deliberately omitted —
    Supabase's own `default now()` sets it on first insert, and it's left untouched
    on later upserts (see upsert_to_supabase), so it ends up meaning "first synced
    to Supabase," not "last touched locally.\""""
    cur = conn.execute(f"SELECT {', '.join(SOLVES_COLUMNS)} FROM solves")
    rows = []
    for record in cur.fetchall():
        row = dict(zip(SOLVES_COLUMNS, record))
        for col in BOOLEAN_COLUMNS:
            if row[col] is not None:
                row[col] = bool(row[col])
        rows.append(row)
    return rows


def get_supabase_latest_print_date(service_key):
    """Query Supabase for the most recent print_date already stored, so a run without
    an explicit --start-date can pick up exactly where the last successful sync left
    off (minus CATCHUP_SAFETY_DAYS of overlap) instead of using a fixed trailing window
    that can leave a permanent gap if a run is missed or delayed. Returns None if the
    table is empty or the request fails for any reason (caller falls back to a fixed
    lookback window in that case)."""
    url = f"{SUPABASE_SOLVES_ENDPOINT}?select=print_date&order=print_date.desc&limit=1"
    headers = {"apikey": service_key, "authorization": f"Bearer {service_key}"}
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as e:
        print(f"  ! Could not determine Supabase's latest print_date ({e}); falling back to a fixed lookback window.", file=sys.stderr)
        return None
    if not data:
        return None
    return datetime.datetime.strptime(data[0]["print_date"], DATE_FORMAT).date()


def upsert_to_supabase(rows, service_key, batch_size=SUPABASE_BATCH_SIZE):
    """Upsert rows into the Supabase solves table via PostgREST, keyed on puzzle_id
    (the primary key). Uses Prefer: resolution=merge-duplicates so this is a true
    upsert (insert-or-update), safe to re-run with the full local dataset every time."""
    if not rows:
        return 0
    url = f"{SUPABASE_SOLVES_ENDPOINT}?on_conflict=puzzle_id"
    headers = {
        "apikey": service_key,
        "authorization": f"Bearer {service_key}",
        "content-type": "application/json",
        "prefer": "resolution=merge-duplicates,return=minimal",
    }
    synced = 0
    for i in range(0, len(rows), batch_size):
        batch = rows[i : i + batch_size]
        body = json.dumps(batch).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            print(f"  ! HTTP {e.code} upserting batch {i}..{i+len(batch)} to Supabase: {e.read()[:500]}", file=sys.stderr)
            continue
        synced += len(batch)
        print(f"  ...synced {synced}/{len(rows)} rows to Supabase")
    return synced


def main():
    parser = argparse.ArgumentParser(description="Pull NYT Crossword solve history into SQLite")
    parser.add_argument("--start-date", default=None, help="YYYY-MM-DD. If omitted: auto-detected from Supabase's latest print_date (minus a safety margin) when SUPABASE_SERVICE_ROLE_KEY is set, else falls back to a fixed lookback window, else 2016-01-01 for a full historical pull with no Supabase configured at all")
    parser.add_argument("--end-date", default=datetime.date.today().strftime(DATE_FORMAT), help="YYYY-MM-DD, default today")
    parser.add_argument("--db", default="crossword_history.db", help="Path to SQLite database file")
    parser.add_argument("--rate-limit", type=float, default=DEFAULT_RATE_LIMIT, help="Requests/sec against NYT servers")
    parser.add_argument("--publish-type", default="daily", help="daily, bonus, or mini")
    parser.add_argument("--skip-supabase", action="store_true", help="Skip syncing to Supabase, even if SUPABASE_SERVICE_ROLE_KEY is set")
    parser.add_argument("--sync-only", action="store_true", help="Skip the NYT fetch entirely (no NYT_S_TOKEN needed) and just push the existing local SQLite rows to Supabase")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    schema_path = os.path.join(script_dir, "schema.sql")
    conn = sqlite3.connect(args.db)
    with open(schema_path) as f:
        conn.executescript(f.read())
    migrate_schema(conn)

    if args.sync_only:
        total = conn.execute("SELECT COUNT(*) FROM solves").fetchone()[0]
        service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        if not service_key:
            print("ERROR: --sync-only requires SUPABASE_SERVICE_ROLE_KEY to be set.", file=sys.stderr)
            sys.exit(1)
        print(f"Syncing all {total} local rows to Supabase ({SUPABASE_URL})...")
        all_rows = fetch_all_rows(conn)
        synced = upsert_to_supabase(all_rows, service_key)
        print(f"Supabase sync done: {synced}/{len(all_rows)} rows upserted.")
        conn.close()
        return

    cookie = os.environ.get("NYT_S_TOKEN")
    if not cookie:
        print("ERROR: set the NYT_S_TOKEN environment variable to your NYT-S cookie value.", file=sys.stderr)
        sys.exit(1)

    end_date = datetime.datetime.strptime(args.end_date, DATE_FORMAT).date()

    if args.start_date:
        start_date = datetime.datetime.strptime(args.start_date, DATE_FORMAT).date()
    else:
        service_key_for_lookup = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        latest = get_supabase_latest_print_date(service_key_for_lookup) if service_key_for_lookup else None
        if latest:
            start_date = latest - datetime.timedelta(days=CATCHUP_SAFETY_DAYS)
            print(f"No --start-date given: resuming from Supabase's latest print_date ({latest}), "
                  f"minus {CATCHUP_SAFETY_DAYS}-day safety margin -> {start_date}")
        elif service_key_for_lookup:
            start_date = end_date - datetime.timedelta(days=FALLBACK_LOOKBACK_DAYS)
            print(f"No --start-date given and Supabase's latest print_date is unknown (empty table or "
                  f"lookup failed): falling back to a {FALLBACK_LOOKBACK_DAYS}-day lookback -> {start_date}")
        else:
            start_date = datetime.datetime.strptime("2016-01-01", DATE_FORMAT).date()
            print("No --start-date given and no SUPABASE_SERVICE_ROLE_KEY set: defaulting to a full "
                  f"historical pull from {start_date}")

    print(f"Fetching puzzle overview for {start_date} .. {end_date} ({args.publish_type})")
    overview_results = fetch_puzzle_overview(cookie, start_date, end_date, args.publish_type)
    print(f"Total puzzles in range: {len(overview_results)}")

    known_ids = get_known_puzzle_ids(conn)
    to_fetch = [o for o in overview_results if o["puzzle_id"] not in known_ids]
    print(f"Already cached: {len(overview_results) - len(to_fetch)}. New to fetch: {len(to_fetch)}")

    delay = 1.0 / args.rate_limit if args.rate_limit > 0 else 0
    fetched = 0
    not_yet_available = 0
    for overview in to_fetch:
        pid = overview["puzzle_id"]
        try:
            detail = fetch_game_detail(cookie, pid)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise NytAuthError(
                    f"NYT rejected the request with HTTP {e.code} while fetching puzzle {pid} "
                    f"({overview['print_date']}) — NYT_S_TOKEN is likely missing/expired. "
                    "Re-extract it from a logged-in browser session (see CLAUDE.md)."
                ) from e
            if e.code == 404:
                # Normal/expected for very recent puzzles — NYT's per-puzzle detail endpoint
                # can lag behind actual play for a bit, regardless of whether it was solved.
                # Not an error: nothing was inserted, so this puzzle_id stays "unknown" and
                # will simply be retried on the next run once NYT's backend catches up.
                print(f"  (puzzle {pid} on {overview['print_date']} not available yet from NYT — will retry next run)")
                not_yet_available += 1
                time.sleep(delay)
                continue
            print(f"  ! HTTP {e.code} fetching puzzle {pid} ({overview['print_date']}): {e.read()[:200]}", file=sys.stderr)
            time.sleep(delay)
            continue
        upsert_row(conn, overview, detail)
        conn.commit()
        fetched += 1
        if fetched % 20 == 0:
            print(f"  ...{fetched}/{len(to_fetch)} fetched")
        time.sleep(delay)

    if not_yet_available:
        print(f"{not_yet_available} puzzle(s) skipped as not-yet-available (not an error).")

    print(f"Done. Fetched {fetched} new puzzles. Database: {os.path.abspath(args.db)}")

    total = conn.execute("SELECT COUNT(*) FROM solves").fetchone()[0]
    solved = conn.execute("SELECT COUNT(*) FROM solves WHERE detail_solved=1").fetchone()[0]
    print(f"Database now has {total} total rows, {solved} solved.")

    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if args.skip_supabase:
        print("Skipping Supabase sync (--skip-supabase).")
    elif not service_key:
        print("Skipping Supabase sync: SUPABASE_SERVICE_ROLE_KEY is not set.", file=sys.stderr)
    else:
        print(f"Syncing all {total} local rows to Supabase ({SUPABASE_URL})...")
        all_rows = fetch_all_rows(conn)
        synced = upsert_to_supabase(all_rows, service_key)
        print(f"Supabase sync done: {synced}/{len(all_rows)} rows upserted.")

    conn.close()


if __name__ == "__main__":
    try:
        main()
    except NytAuthError as e:
        # Distinct exit code + message so this is unmistakable in CI logs / the
        # GitHub Actions failure email, not just "something broke."
        print(f"AUTH ERROR: {e}", file=sys.stderr)
        sys.exit(2)
