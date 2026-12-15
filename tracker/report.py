"""Daily YouTube performance report (NEET / Class 12 / Foundation columns).

Numbers per group = sum over the group's channels (see report_groups.json):
  Content Created      public uploads published that day (India time), split into Live / Video / Short
  Views, Watch Hours   YouTube Analytics for that day
  Subscribers Gain     new subscribers only (decided 8 Dec 2026; lost subs are not subtracted)
  Lead Generated       typed in by the team (not YouTube data)
  Lifetime Views/Subs  public channel totals from the snapshot taken closest after that day
"""
import html
import json
import re
from datetime import date, datetime, timedelta, timezone

from . import db
from .config import ROOT

GROUPS_FILE = ROOT / "report_groups.json"
IST = timezone(timedelta(hours=5, minutes=30))

ROWS = ["Content Created", "Views", "Total Watch Hours", "Subscribers Gain",
        "Lead Generated", "Lifetime Views", "Lifetime Subscribers"]



# --------------------------------------------------------------------------
# Config + manual inputs
# --------------------------------------------------------------------------

def load_groups() -> dict[str, list[dict]]:
    return json.loads(GROUPS_FILE.read_text(encoding="utf-8"))["groups"]


def _conn():
    return db.connect()


def sync_groups_table() -> int:
    """Copy report_groups.json and excluded_channels.json into a `channel_groups` table
    (channel_id, grp, excluded) so SQL tools like Metabase can group and filter channels.
    Channels in no column get grp 'Not in report'."""
    try:
        excluded = {c["id"] for c in json.loads((ROOT / "excluded_channels.json").read_text(encoding="utf-8"))["channels"]}
    except (OSError, ValueError, KeyError):
        excluded = set()
    grp = {c["id"]: g for g, chans in load_groups().items() for c in chans}
    with db.session() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS channel_groups (channel_id TEXT PRIMARY KEY, grp TEXT, excluded INTEGER)")
        conn.execute("DELETE FROM channel_groups")
        ids = [r[0] for r in conn.execute("SELECT channel_id FROM channels")]
        conn.executemany("INSERT INTO channel_groups VALUES (?,?,?)",
                         [(i, grp.get(i, "Not in report"), int(i in excluded)) for i in ids])
        # One row per date, declared DATE: Metabase's Trend cards need a real date column
        conn.execute("CREATE TABLE IF NOT EXISTS calendar (day DATE PRIMARY KEY)")
        if not conn.execute("SELECT 1 FROM calendar LIMIT 1").fetchone():
            conn.execute("""INSERT INTO calendar (day)
                            WITH RECURSIVE c(d) AS (SELECT '2020-01-01' UNION ALL
                                 SELECT date(d, '+1 day') FROM c WHERE d < '2035-12-31')
                            SELECT d FROM c""")
    return len(ids)


def get_manual(day: date) -> dict:
    conn = _conn()
    try:
        rows = conn.execute("SELECT grp, field, value FROM report_manual WHERE day=?", (day.isoformat(),))
        return {(r["grp"], r["field"]): r["value"] for r in rows}
    finally:
        conn.close()


def save_manual(day: date, values: dict) -> None:
    """values: {(grp, field): value}; empty values are deleted."""
    conn = _conn()
    try:
        for (grp, field), value in values.items():
            if value in (None, ""):
                conn.execute("DELETE FROM report_manual WHERE day=? AND grp=? AND field=?",
                             (day.isoformat(), grp, field))
            else:
                conn.execute("INSERT INTO report_manual (day, grp, field, value) VALUES (?,?,?,?) "
                             "ON CONFLICT (day, grp, field) DO UPDATE SET value=excluded.value",
                             (day.isoformat(), grp, field, str(value)))
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------

def iso_seconds(iso) -> float | None:
    if not isinstance(iso, str):
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso)
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def video_kind(content_type, duration_iso) -> str:
    if content_type == "liveStream":
        return "Live"
    if content_type == "shorts":
        return "Short"
    if content_type == "videoOnDemand":
        return "Video"
    secs = iso_seconds(duration_iso)  # not classified yet (no views): guess from length
    return "Short" if secs is not None and 0 < secs <= 180 else "Video"


def data_available_until(ids: list[str]) -> date | None:
    """Last day YouTube has analytics for, for all of these channels."""
    conn = db.connect()
    try:
        marks = ",".join("?" * len(ids))
        rows = conn.execute(f"SELECT channel_id, MAX(day) AS d FROM channel_daily "
                            f"WHERE channel_id IN ({marks}) GROUP BY channel_id", ids).fetchall()
        days = [r["d"] for r in rows if r["d"]]
        return date.fromisoformat(min(days)) if days else None
    finally:
        conn.close()


def all_report_ids() -> list[str]:
    return [c["id"] for chans in load_groups().values() for c in chans]


def build_report(day: date) -> dict:
    """Returns {"day", "groups": {name: {...metrics...}}, "available_until", "uploads", "top_videos"}."""
    groups = load_groups()
    conn = db.connect()
    manual = get_manual(day)
    # Snapshot cut-off: end of the report day in India time.
    cutoff = (datetime.combine(day + timedelta(days=1), datetime.min.time(), IST)
              .astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    out = {"day": day, "groups": {}, "uploads": [], "top_videos": [],
           "available_until": data_available_until(all_report_ids())}
    try:
        for g, chans in groups.items():
            ids = [c["id"] for c in chans]
            marks = ",".join("?" * len(ids))

            a = conn.execute(f"""SELECT COALESCE(SUM(views),0) v, COALESCE(SUM(minutes_watched),0) m,
                                 COALESCE(SUM(subscribers_gained),0) sg, COALESCE(SUM(subscribers_lost),0) sl
                                 FROM channel_daily WHERE day=? AND channel_id IN ({marks})""",
                             (day.isoformat(), *ids)).fetchone()

            # Uploads published on `day` in India time
            lo = (day - timedelta(days=1)).isoformat()
            hi = (day + timedelta(days=2)).isoformat()
            vids = conn.execute(f"""SELECT v.video_id, v.title, v.published_at, v.content_type, v.duration,
                                    c.title AS channel FROM videos v JOIN channels c ON c.channel_id=v.channel_id
                                    WHERE v.channel_id IN ({marks}) AND v.published_at BETWEEN ? AND ?
                                    AND COALESCE(v.privacy, 'public') = 'public'""",
                                (*ids, lo, hi)).fetchall()
            uploads = []
            for v in vids:
                pub = datetime.fromisoformat(v["published_at"].replace("Z", "+00:00")).astimezone(IST)
                if pub.date() == day:
                    uploads.append({"group": g, "channel": v["channel"], "title": v["title"],
                                    "video_id": v["video_id"], "published": pub.strftime("%H:%M"),
                                    "kind": video_kind(v["content_type"], v["duration"]),
                                    "length": iso_seconds(v["duration"])})
            out["uploads"] += uploads
            kinds = {k: sum(1 for u in uploads if u["kind"] == k) for k in ("Live", "Video", "Short")}

            # Lifetime totals: latest snapshot up to the end of the day; else the earliest one we have
            life_v = life_s = 0
            approx = False
            for cid in ids:
                s = conn.execute("SELECT views, subscribers FROM channel_snapshots WHERE channel_id=? "
                                 "AND captured_at <= ? ORDER BY captured_at DESC LIMIT 1", (cid, cutoff)).fetchone()
                if s is None:
                    s = conn.execute("SELECT views, subscribers FROM channel_snapshots WHERE channel_id=? "
                                     "ORDER BY captured_at LIMIT 1", (cid,)).fetchone()
                    approx = approx or (s is not None and (s["views"] or 0) > 0)
                if s:
                    life_v += s["views"] or 0
                    life_s += s["subscribers"] or 0

            leads = manual.get((g, "leads"))
            out["groups"][g] = {
                "channels": chans,
                "content": len(uploads), "kinds": kinds,
                "views": int(a["v"]), "watch_hours": a["m"] / 60,
                "subs_gain": int(a["sg"]), "subs_net": int(a["sg"] - a["sl"]), "subs_gained": int(a["sg"]), "subs_lost": int(a["sl"]),
                "leads": int(leads) if leads not in (None, "") else None,
                "lifetime_views": life_v, "lifetime_subs": life_s, "lifetime_approx": approx,
            }

            top = conn.execute(f"""SELECT v.title, c.title AS channel, d.views, d.minutes_watched, d.subscribers_gained
                                   FROM video_daily d JOIN videos v ON v.video_id=d.video_id
                                   JOIN channels c ON c.channel_id=v.channel_id
                                   WHERE d.day=? AND v.channel_id IN ({marks}) ORDER BY d.views DESC LIMIT 3""",
                               (day.isoformat(), *ids)).fetchall()
            out["top_videos"] += [{"group": g, **dict(t)} for t in top]
    finally:
        conn.close()
    out["achievement"] = manual.get(("_all", "achievement"), "")
    # Report cells typed over by hand in edit mode: field 'cell:<row label>'
    out["overrides"] = {(g, f[5:]): v for (g, f), v in manual.items() if f.startswith("cell:")}
    return out


# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------

def fmt_mn(n: int) -> str:
    return f"{n / 1e6:.2f} Mn"


def fmt_k(n: int) -> str:
    return f"{n / 1000:.2f}K".replace(".00K", "K")


def content_text(g: dict) -> str:
    parts = []
    names = {"Live": ("Live", "Lives"), "Video": ("Long Video", "Long Videos"), "Short": ("Short", "Shorts")}
    for k in ("Live", "Video", "Short"):
        n = g["kinds"][k]
        if n:
            parts.append(f"{n} {names[k][0] if n == 1 else names[k][1]}")
    return f"{g['content']}" + (f" ({', '.join(parts)})" if parts else "")


def computed_cell(g: dict, label: str) -> str:
    """A report cell as calculated from the data."""
    if label == "Content Created":
        return content_text(g)
    if label == "Views":
        return f"{g['views']:,}"
    if label == "Total Watch Hours":
        return f"{g['watch_hours']:,.1f}"
    if label == "Subscribers Gain":
        return f"{g['subs_gain']:,}"
    if label == "Lead Generated":
        return "" if g["leads"] is None else f"{g['leads']:,}"
    if label == "Lifetime Views":
        return fmt_mn(g["lifetime_views"]) + (" *" if g["lifetime_approx"] else "")
    if label == "Lifetime Subscribers":
        return fmt_k(g["lifetime_subs"]) + (" *" if g["lifetime_approx"] else "")
    return ""


def cell(rep: dict, gname: str, label: str) -> str:
    """A report cell as shown: the hand-typed value if there is one, else the calculated one."""
    ov = rep.get("overrides", {}).get((gname, label))
    return ov if ov not in (None, "") else computed_cell(rep["groups"][gname], label)


def save_cell_overrides(day: date, values: dict) -> None:
    """values: {(group, row label): text}; empty text removes the override."""
    save_manual(day, {(g, f"cell:{label}"): v for (g, label), v in values.items()})


def _same(s):
    return s


def table_cells(rep: dict, tx=_same) -> list[list[str]]:
    """Rows of the YouTube table as display strings (first cell = row label).
    `tx` renames fixed texts (the dashboard passes its rename function)."""
    return [[tx(label)] + [cell(rep, g, label) for g in rep["groups"]] for label in ROWS]


def title(rep: dict, tx=_same) -> str:
    d = rep["day"]
    return f"{d.day} {d.strftime('%b')} " + tx("YT Performance Report")


def to_html(rep: dict, standalone: bool = True, tx=_same) -> str:
    e = html.escape
    groups = list(rep["groups"])
    head = "".join(f"<th>{e(tx(g))}</th>" for g in groups)
    body = "".join(
        "<tr>" + f"<td class='lbl'>{e(r[0])}</td>" + "".join(f"<td>{e(c)}</td>" for c in r[1:]) + "</tr>"
        for r in table_cells(rep, tx))
    approx = any(g["lifetime_approx"] for g in rep["groups"].values())
    note = ("<p class='note'>" + e(tx("* Lifetime totals are from the first snapshot the tracker took "
            "(after this day), so they are slightly higher than on the day itself.")) + "</p>") if approx else ""
    ach = ""
    if rep.get("achievement"):
        ach = (f"<h2>{e(tx('Achievement of the Day:'))}</h2>"
               f"<p class='ach'>{e(rep['achievement']).replace(chr(10), '<br>')}</p>")
    css = """
      .rep{font-family:Arial,Helvetica,sans-serif;color:#000;max-width:780px;margin:24px auto;background:#fff}
      .rep h1{color:#1f4e79;text-align:center;font-size:26px;margin:0 0 28px}
      .rep h2{color:#1f2d4d;font-size:17px;margin:28px 0 8px}
      .rep table{border-collapse:collapse;width:100%;margin-bottom:12px}
      .rep td,.rep th{border:1.5px solid #000;padding:6px 8px;font-size:14px;text-align:center}
      .rep th{background:#f6b26b;font-weight:bold}
      .rep th.sec{background:#4a86e8;color:#fff;text-align:left;font-size:16px}
      .rep td.lbl{text-align:left;font-weight:bold;width:24%}
      .rep .note{font-size:12px;color:#555}
      .rep .ach{font-weight:bold;color:#1f2d4d;font-size:15px;line-height:1.5}
    """
    inner = (f"<div class='rep'><h1>{e(title(rep, tx))}</h1>"
             f"<table><tr><th class='sec'>{e(tx('Youtube'))}</th>"
             f"{''.join('<th class=sec></th>' for _ in groups)}</tr>"
             f"<tr><th></th>{head}</tr>{body}</table>{note}{ach}</div>")
    if not standalone:
        return f"<style>{css}</style>{inner}"
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{e(title(rep, tx))}</title>"
            f"<style>body{{background:#fff}}{css}@media print{{.rep{{margin:0 auto}}}}</style></head>"
            f"<body>{inner}</body></html>")


def to_text(rep: dict, tx=_same) -> str:
    """Plain text version for WhatsApp / email (uses the same row names as the table)."""
    lines = [f"*{title(rep, tx)}*", ""]
    for name in rep["groups"]:
        lines.append(f"*{tx(name)}*")
        for label in ROWS:
            v = cell(rep, name, label)
            if v:
                lines.append(f"{tx(label)}: {v}")
        lines.append("")
    if rep.get("achievement"):
        lines += [f"*{tx('Achievement of the Day:')}*", rep["achievement"]]
    return "\n".join(lines).strip()
