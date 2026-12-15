"""Hand corrections to any stored number (dashboard edit mode).

An edit is written straight into its data table, so every total, chart and the daily
report use it, and it is recorded in `edits` so db.upsert puts it back after each
collect run.
"""
import json

from . import db

# Tables and columns that may be edited (guards the SQL built from these names).
EDITABLE = {
    "channel_daily": ["views", "minutes_watched", "avg_view_duration_s", "avg_view_percentage",
                      "subscribers_gained", "subscribers_lost", "likes", "comments", "shares", "impressions", "ctr"],
    "channel_snapshots": ["subscribers", "views", "video_count"],
    "traffic_daily": ["views", "minutes_watched"],
    "daily_breakdown": ["views", "minutes_watched", "subscribers_gained"],
    "window_list": ["views", "minutes_watched"],
    "video_window": ["views", "minutes_watched", "avg_view_duration_s", "avg_view_percentage",
                     "subscribers_gained", "likes", "comments", "shares"],
    "video_daily": ["views", "minutes_watched", "avg_view_duration_s", "avg_view_percentage", "likes",
                    "subscribers_gained", "impressions", "ctr"],
    "video_snapshots": ["views", "likes", "comments"],
}


def _check(tbl: str, col: str) -> None:
    if col not in EDITABLE.get(tbl, []):
        raise ValueError(f"{tbl}.{col} can't be edited")


def save(changes: list[tuple[str, dict, str, float | None]]) -> int:
    """changes: [(table, primary-key dict, column, new value)]. Returns how many were saved."""
    with db.session() as conn:
        for tbl, keys, col, value in changes:
            _check(tbl, col)
            kj = json.dumps(keys, sort_keys=True)
            where = " AND ".join(f"{k}=?" for k in keys)
            row = conn.execute(f"SELECT {col} FROM {tbl} WHERE {where}", tuple(keys.values())).fetchone()
            if row is None:
                continue
            conn.execute("INSERT INTO edits (tbl, keys, col, value, original) VALUES (?,?,?,?,?) "
                         "ON CONFLICT (tbl, keys, col) DO UPDATE SET value=excluded.value, "
                         "edited_at=datetime('now')", (tbl, kj, col, value, row[0]))
            conn.execute(f"UPDATE {tbl} SET {col}=? WHERE {where}", (value, *keys.values()))
    return len(changes)


def undo(items: list[tuple[str, str, str]] | None = None) -> None:
    """items: [(table, keys JSON, column)]; None = undo every edit. Restores the original value."""
    with db.session() as conn:
        rows = conn.execute("SELECT tbl, keys, col, original FROM edits").fetchall()
        for r in rows:
            if items is not None and (r["tbl"], r["keys"], r["col"]) not in items:
                continue
            keys = json.loads(r["keys"])
            conn.execute(f"UPDATE {r['tbl']} SET {r['col']}=? WHERE " + " AND ".join(f"{k}=?" for k in keys),
                         (r["original"], *keys.values()))
            conn.execute("DELETE FROM edits WHERE tbl=? AND keys=? AND col=?", (r["tbl"], r["keys"], r["col"]))


def get_display(scope: str) -> dict[str, str]:
    conn = db.connect()
    try:
        return {r["item"]: r["value"] for r in
                conn.execute("SELECT item, value FROM display_overrides WHERE scope=?", (scope,))}
    finally:
        conn.close()


def set_display(scope: str, values: dict[str, str | None]) -> None:
    """values: {item: text}; None or '' removes the override (back to the calculated number)."""
    with db.session() as conn:
        for item, v in values.items():
            if v in (None, ""):
                conn.execute("DELETE FROM display_overrides WHERE scope=? AND item=?", (scope, item))
            else:
                conn.execute("INSERT INTO display_overrides (scope, item, value) VALUES (?,?,?) "
                             "ON CONFLICT (scope, item) DO UPDATE SET value=excluded.value, "
                             "edited_at=datetime('now')", (scope, item, str(v)))


def all_display() -> list[dict]:
    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM display_overrides ORDER BY edited_at DESC")]
    finally:
        conn.close()


def count_all() -> int:
    """Every hand change: data edits, typed-over cards/cells, typed-over report cells."""
    conn = db.connect()
    try:
        return sum(conn.execute(sql).fetchone()[0] for sql in (
            "SELECT COUNT(*) FROM edits", "SELECT COUNT(*) FROM display_overrides",
            "SELECT COUNT(*) FROM report_manual WHERE field LIKE 'cell:%'"))
    finally:
        conn.close()


def reset_all() -> None:
    """Back to the original YouTube numbers everywhere. Team inputs (leads,
    achievement of the day) are kept: they aren't YouTube numbers."""
    undo()
    with db.session() as conn:
        conn.execute("DELETE FROM display_overrides")
        conn.execute("DELETE FROM report_manual WHERE field LIKE 'cell:%'")


def all_edits() -> list[dict]:
    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM edits ORDER BY edited_at DESC")]
    finally:
        conn.close()
