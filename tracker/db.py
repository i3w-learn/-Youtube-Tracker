"""SQLite storage."""
import re
import sqlite3
from contextlib import contextmanager

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    channel_id      TEXT PRIMARY KEY,
    title           TEXT,
    uploads_playlist TEXT,
    added_at        TEXT DEFAULT (datetime('now'))
);

-- Public totals captured at each collect run (Data API only returns "now").
CREATE TABLE IF NOT EXISTS channel_snapshots (
    channel_id  TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    subscribers INTEGER,
    views       INTEGER,
    video_count INTEGER,
    PRIMARY KEY (channel_id, captured_at)
);

CREATE TABLE IF NOT EXISTS videos (
    video_id     TEXT PRIMARY KEY,
    channel_id   TEXT NOT NULL,
    title        TEXT,
    published_at TEXT,
    duration     TEXT,
    privacy      TEXT
);

CREATE TABLE IF NOT EXISTS video_snapshots (
    video_id    TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    views       INTEGER,
    likes       INTEGER,
    comments    INTEGER,
    PRIMARY KEY (video_id, captured_at)
);

-- Daily channel analytics (YouTube Analytics API, owner-only).
CREATE TABLE IF NOT EXISTS channel_daily (
    channel_id             TEXT NOT NULL,
    day                    TEXT NOT NULL,
    views                  INTEGER,
    minutes_watched        REAL,
    avg_view_duration_s    REAL,
    avg_view_percentage    REAL,
    subscribers_gained     INTEGER,
    subscribers_lost       INTEGER,
    likes                  INTEGER,
    comments               INTEGER,
    shares                 INTEGER,
    impressions            INTEGER,
    ctr                    REAL,
    PRIMARY KEY (channel_id, day)
);

CREATE TABLE IF NOT EXISTS traffic_daily (
    channel_id      TEXT NOT NULL,
    day             TEXT NOT NULL,
    source          TEXT NOT NULL,
    views           INTEGER,
    minutes_watched REAL,
    PRIMARY KEY (channel_id, day, source)
);

CREATE TABLE IF NOT EXISTS video_daily (
    video_id            TEXT NOT NULL,
    day                 TEXT NOT NULL,
    views               INTEGER,
    minutes_watched     REAL,
    avg_view_duration_s REAL,
    avg_view_percentage REAL,
    likes               INTEGER,
    subscribers_gained  INTEGER,
    impressions         INTEGER,
    ctr                 REAL,
    PRIMARY KEY (video_id, day)
);

CREATE TABLE IF NOT EXISTS reporting_jobs (
    job_id          TEXT PRIMARY KEY,
    channel_id      TEXT NOT NULL,
    report_type_id  TEXT NOT NULL,
    name            TEXT,
    created_at      TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS report_downloads (
    report_id       TEXT PRIMARY KEY,
    job_id          TEXT NOT NULL,
    start_time      TEXT,
    end_time        TEXT,
    downloaded_at   TEXT DEFAULT (datetime('now'))
);

-- Daily channel numbers split by one dimension:
--   dim='format'     key = shorts / videoOnDemand / liveStream / ...
--   dim='subscribed' key = SUBSCRIBED / UNSUBSCRIBED
CREATE TABLE IF NOT EXISTS daily_breakdown (
    channel_id         TEXT NOT NULL,
    day                TEXT NOT NULL,
    dim                TEXT NOT NULL,
    key                TEXT NOT NULL,
    views              INTEGER,
    minutes_watched    REAL,
    subscribers_gained INTEGER,
    PRIMARY KEY (channel_id, day, dim, key)
);

-- Top-N lists for a rolling window ending on the collect date (replaced each run):
--   dim='search' key = YouTube search term
--   dim='city'   key = city name, extra = country code
CREATE TABLE IF NOT EXISTS window_list (
    channel_id      TEXT NOT NULL,
    window_days     INTEGER NOT NULL,
    dim             TEXT NOT NULL,
    key             TEXT NOT NULL,
    extra           TEXT,
    rank            INTEGER,
    views           INTEGER,
    minutes_watched REAL,
    PRIMARY KEY (channel_id, window_days, dim, key)
);

-- Per-video totals for a rolling window (top 200 per format, replaced each run).
CREATE TABLE IF NOT EXISTS video_window (
    channel_id          TEXT NOT NULL,
    window_days         INTEGER NOT NULL,
    video_id            TEXT NOT NULL,
    content_type        TEXT,
    views               INTEGER,
    minutes_watched     REAL,
    avg_view_duration_s REAL,
    avg_view_percentage REAL,
    subscribers_gained  INTEGER,
    likes               INTEGER,
    comments            INTEGER,
    shares              INTEGER,
    PRIMARY KEY (channel_id, window_days, video_id)
);

-- Daily report inputs typed by the team (leads, achievement of the day).
CREATE TABLE IF NOT EXISTS report_manual (
    day   TEXT NOT NULL,
    grp   TEXT NOT NULL,     -- group name, or '_all' for report-wide fields
    field TEXT NOT NULL,     -- 'leads' or 'achievement'
    value TEXT,
    PRIMARY KEY (day, grp, field)
);

-- Numbers corrected by hand in the dashboard's edit mode. They are written into the
-- data tables and put back after every collect run, so YouTube data never overwrites them.
CREATE TABLE IF NOT EXISTS edits (
    tbl       TEXT NOT NULL,     -- data table, e.g. channel_daily
    keys      TEXT NOT NULL,     -- JSON of the row's primary key, e.g. {"channel_id": "...", "day": "..."}
    col       TEXT NOT NULL,
    value     REAL,
    original  REAL,              -- value before the first edit (restored on undo)
    edited_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (tbl, keys, col)
);

-- A shown number typed over directly (a card or table cell in edit mode). Applies to that
-- exact screen + period only, e.g. scope 'all|2026-11-28|2026-12-04', item 'Views|value'.
CREATE TABLE IF NOT EXISTS display_overrides (
    scope     TEXT NOT NULL,
    item      TEXT NOT NULL,
    value     TEXT,
    edited_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (scope, item)
);
"""


_MIGRATIONS = [
    "ALTER TABLE channel_daily ADD COLUMN impressions INTEGER",
    "ALTER TABLE channel_daily ADD COLUMN ctr REAL",
    "ALTER TABLE video_daily ADD COLUMN impressions INTEGER",
    "ALTER TABLE video_daily ADD COLUMN ctr REAL",
    "ALTER TABLE videos ADD COLUMN content_type TEXT",
]


def replace_rows(conn: sqlite3.Connection, table: str, where: dict, rows: list[dict]) -> int:
    """Delete rows matching `where`, then insert `rows` (for lists that are rebuilt each run)."""
    conn.execute(
        f"DELETE FROM {table} WHERE " + " AND ".join(f"{k}=?" for k in where),
        tuple(where.values()),
    )
    return upsert(conn, table, rows)


_schema_ready = False


def _init_schema(conn: sqlite3.Connection) -> None:
    """Create tables / add new columns. Done once per process, not on every connect,
    so the dashboard doesn't need a write lock while the daily job is running."""
    global _schema_ready
    if _schema_ready:
        return
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    needed = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA))
    if not needed <= have:
        conn.executescript(SCHEMA)
    for stmt in _MIGRATIONS:
        table, col = re.search(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", stmt).groups()
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(stmt)
    conn.commit()
    try:
        # WAL: readers (dashboard) never wait for the writer (daily job), and vice versa.
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    _schema_ready = True


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=60)  # wait up to 60 s for a lock instead of failing
    conn.row_factory = sqlite3.Row
    _init_schema(conn)
    return conn


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _primary_key(conn: sqlite3.Connection, table: str) -> list[str]:
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [r["name"] for r in sorted(info, key=lambda r: r["pk"]) if r["pk"] > 0]


def upsert(conn: sqlite3.Connection, table: str, rows: list[dict]) -> int:
    """Insert rows; if a row with the same primary key exists, update only the
    columns given here. Columns not in `rows` keep their stored values, so the
    Analytics collector and the Reporting loader can fill the same table
    (e.g. channel_daily) without wiping each other's columns."""
    if not rows:
        return 0
    cols = list(rows[0].keys())
    pk = _primary_key(conn, table)
    updates = [c for c in cols if c not in pk]
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join('?' for _ in cols)}) "
        f"ON CONFLICT ({', '.join(pk)}) DO "
        + (f"UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in updates)}" if updates else "NOTHING")
    )
    conn.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])
    reapply_edits(conn, table)
    return len(rows)


def reapply_edits(conn: sqlite3.Connection, table: str) -> None:
    """Put hand-edited numbers back on top of freshly collected rows."""
    import json
    for r in conn.execute("SELECT keys, col, value FROM edits WHERE tbl=?", (table,)).fetchall():
        keys = json.loads(r[0])
        conn.execute(f"UPDATE {table} SET {r[1]}=? WHERE " + " AND ".join(f"{k}=?" for k in keys),
                     (r[2], *keys.values()))
