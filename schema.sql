-- Crossword Analytics — SQLite schema
-- One row per daily puzzle, combining overview metadata (from /v3/puzzles.json)
-- with solve stats (from /v6/game/{id}.json). 1:1 relationship, so kept as a single table
-- for simplicity (personal single-user project, no need to normalize further).

CREATE TABLE IF NOT EXISTS solves (
    puzzle_id           INTEGER PRIMARY KEY,
    print_date          TEXT NOT NULL,       -- YYYY-MM-DD
    day_of_week         TEXT NOT NULL,       -- Monday, Tuesday, ...
    publish_type        TEXT,                -- daily, bonus, mini
    author              TEXT,
    editor              TEXT,
    title               TEXT,
    format_type         TEXT,
    percent_filled      INTEGER,             -- from overview (0-100)
    solved              INTEGER,             -- 0/1, from overview
    star                TEXT,                -- gold/silver/null, from overview

    -- from game detail (calcs / firsts)
    seconds_spent_solving INTEGER,
    detail_percent_filled INTEGER,
    detail_solved          INTEGER,          -- 0/1
    opened_ts              INTEGER,          -- unix timestamp, first opened
    solved_ts               INTEGER,         -- unix timestamp, when solved (null if unsolved)
    checked_ts              INTEGER,         -- unix timestamp of first "check" assist use, null if never used
    revealed_ts             INTEGER,         -- unix timestamp of first "reveal" assist use, null if never used
    used_assist              INTEGER,        -- 0/1 convenience flag: 1 if checked_ts or revealed_ts is set

    fetched_at           TEXT NOT NULL       -- ISO timestamp of when we pulled this row
);

CREATE INDEX IF NOT EXISTS idx_solves_print_date ON solves(print_date);
CREATE INDEX IF NOT EXISTS idx_solves_day_of_week ON solves(day_of_week);
