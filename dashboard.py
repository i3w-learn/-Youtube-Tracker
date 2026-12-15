"""Streamlit dashboard.  Run:  streamlit run dashboard.py"""
from datetime import date, timedelta

import pandas as pd
import plotly.express as px
import streamlit as st

from tracker import db


def _reload_changed_modules():
    """Streamlit reruns dashboard.py when it changes but keeps old copies of tracker/*.py and ui_*.py.
    Reload any of those whose file changed since it was loaded, so an open dashboard never runs stale code."""
    import importlib
    import os
    import sys
    for name, mod in list(sys.modules.items()):
        if not (name == "tracker" or name.startswith("tracker.") or name.startswith("ui_")):
            continue
        f = getattr(mod, "__file__", None)
        if not f:
            continue
        try:
            m = os.path.getmtime(f)
        except OSError:
            continue
        seen = getattr(mod, "_loaded_mtime", None)
        if seen is None:  # first time we see it (fresh import): it is current
            mod._loaded_mtime = m
        elif seen != m:
            try:
                importlib.reload(mod)
                mod._loaded_mtime = m
            except Exception:
                pass


_reload_changed_modules()


@st.cache_resource
def _no_power_throttling() -> bool:
    """Windows 11 slows down ("efficiency mode") programs whose window is in the background, like the
    black 'Open Dashboard' window. Opt this server out so clicks stay fast."""
    try:
        import ctypes
        from ctypes import wintypes

        class _State(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        s = _State(1, 0x1 | 0x4, 0)  # execution speed + timer resolution: not throttled
        ok = k32.SetProcessInformation(wintypes.HANDLE(k32.GetCurrentProcess()), 4,  # ProcessPowerThrottling
                                       ctypes.byref(s), ctypes.sizeof(s))
        k32.SetPriorityClass(wintypes.HANDLE(k32.GetCurrentProcess()), 0x00008000)  # ABOVE_NORMAL
        return bool(ok)
    except Exception:
        return False


_no_power_throttling()

st.set_page_config(page_title="YouTube Tracker", layout="wide")

import ui_text  # noqa: E402  every shown text can be renamed in edit mode
ui_text.install()
ui_text.start_run()

FORMAT_LABELS = {
    "videoOnDemand": "Videos", "shorts": "Shorts", "liveStream": "Live",
    "story": "Stories", "post": "Posts", "posts": "Posts",
    "creatorContentTypeUnspecified": "Other (channel page, etc.)",
}
FORMAT_ORDER = ["Videos", "Shorts", "Live", "Stories", "Posts", "Other (channel page, etc.)"]
SUB_LABELS = {"SUBSCRIBED": "Subscribers", "UNSUBSCRIBED": "Non-subscribers"}
WAITING = "Comes from YouTube's daily reach reports; the first ones arrive 1-2 days after setup."


@st.cache_data(ttl=300)
@st.cache_resource
def _keep_db_open():
    """One idle connection held for the server's lifetime. Without it, every read closes the last
    connection and SQLite deletes and re-creates its -wal/-shm files (slow on Windows, and it wakes
    Streamlit's file watcher and the antivirus each time)."""
    import sqlite3
    return sqlite3.connect(db.DB_PATH, check_same_thread=False)


_keep_db_open()


def q(sql: str, params: tuple = ()) -> pd.DataFrame:
    conn = db.connect()
    try:
        return pd.read_sql_query(sql, conn, params=params)
    finally:
        conn.close()


def dur(seconds) -> str:
    """Seconds -> m:ss or h:mm:ss."""
    if seconds is None or pd.isna(seconds):
        return "–"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_label(key: str) -> str:
    return FORMAT_LABELS.get(key, key)


def iso_seconds(iso) -> float:
    """YouTube ISO-8601 duration (e.g. PT1H2M3S, P1DT2H) -> seconds."""
    import re
    if not isinstance(iso, str):
        return float("nan")
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso)
    if not m:
        return float("nan")
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


LENGTH_BUCKETS = [("Any length", 0, float("inf")), ("Under 10 min", 0, 600),
                  ("10-60 min", 600, 3600), ("Over 1 hour", 3600, float("inf"))]

# ---- Colours used everywhere, so a format / group / up-down always looks the same
UP, DOWN, FLAT = "#1a7f37", "#cf222e", "#8c959f"
FORMAT_COLORS = {"Videos": "#2563eb", "Shorts": "#e11d48", "Live": "#f59e0b", "Stories": "#8b5cf6",
                 "Posts": "#14b8a6", "Other (channel page, etc.)": "#b6bcc4"}
GROUP_COLORS = {"NEET": "#2563eb", "Class 12": "#f59e0b", "Foundation 9 & 10": "#10b981", "Other": "#8b5cf6", "Not in report": "#b6bcc4"}
TRAFFIC_LABELS = {
    "YT_SEARCH": "YouTube search", "RELATED_VIDEO": "Suggested videos", "SUBSCRIBER": "Browse / home & subscriptions",
    "SHORTS": "Shorts feed", "EXT_URL": "External sites & apps", "NO_LINK_OTHER": "Direct / unknown",
    "PLAYLIST": "Playlists", "YT_CHANNEL": "Channel pages", "YT_OTHER_PAGE": "Other YouTube pages",
    "NOTIFICATION": "Notifications", "END_SCREEN": "End screens", "ANNOTATION": "Cards & annotations",
    "ADVERTISING": "Ads", "CAMPAIGN_CARD": "Campaign cards", "HASHTAGS": "Hashtag pages", "LIVE_REDIRECT": "Live redirect",
    "SOUND_PAGE": "Sound pages", "PRODUCT_PAGE": "Product pages", "VIDEO_REMIXES": "Remixes", "YT_PLAYLIST_PAGE": "Playlist pages",
    "SHORTS_CONTENT_LINKS": "Links in Shorts", "IMMERSIVE_LIVE": "Live feed",
}
px.defaults.template = "plotly_white"
px.defaults.color_discrete_sequence = px.colors.qualitative.Safe


def _shade(v, strong=20, weak=5):
    """Green for up, red for down; stronger fill for bigger moves, grey for small ones."""
    if v is None or pd.isna(v):
        return ""
    if abs(v) < weak:
        return f"color:{FLAT}"
    rgb, col = ("26,127,55", UP) if v > 0 else ("207,34,46", DOWN)
    alpha = .22 if abs(v) >= strong else .10
    return f"color:{col};background-color:rgba({rgb},{alpha});font-weight:600"


def color_changes(df: pd.DataFrame, pct_cols=(), sign_cols=()):
    """Styler: % change columns shaded by size, +/- count columns coloured by sign."""
    s = df.style
    pct_cols = [c for c in pct_cols if c in df]
    sign_cols = [c for c in sign_cols if c in df]
    if pct_cols:
        s = s.map(_shade, subset=pct_cols)
    if sign_cols:
        s = s.map(lambda v: _shade(v, strong=float("inf"), weak=1e-9), subset=sign_cols)
    return s


def tidy(fig, height=None, legend_top=True):
    """Common chart look: no clutter, legend on top, compact margins."""
    fig.update_layout(margin=dict(l=10, r=10, t=50, b=10), title_font_size=16)
    if legend_top:
        fig.update_layout(legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0, title=None))
    if height:
        fig.update_layout(height=height)
    fig.update_xaxes(title=None)
    return fig


def change_bars(df: pd.DataFrame, label: str, value: str, title: str, fmt=".0f", suffix="%"):
    """Horizontal bars going right (green) for up and left (red) for down."""
    d = df.dropna(subset=[value]).sort_values(value)
    # A tiny channel going +1,800% would squash every other bar: cap the bar length
    # (the label still shows the real number).
    cap = None
    if suffix == "%" and not d.empty:
        cap = max(100.0, float(d[value].abs().quantile(.75)) * 2)
    shown_len = d[value].clip(-cap, cap) if cap else d[value]
    fig = px.bar(d, x=shown_len, y=label, orientation="h", title=title,
                 text=d[value].map(lambda v: f"{v:+{fmt}}{suffix}" + (" ▸" if cap and v > cap else "")))
    fig.update_traces(marker_color=[UP if v >= 0 else DOWN for v in d[value]], textposition="outside",
                      cliponaxis=False)
    fig.update_yaxes(title=None)
    # Leave room on both sides so the value labels outside the bars are never cut off
    lo, hi = (float(shown_len.min()), float(shown_len.max())) if not d.empty else (0.0, 1.0)
    span = max(hi, 0) - min(lo, 0) or 1
    fig.update_xaxes(zeroline=True, zerolinecolor="#57606a", zerolinewidth=1.5, ticksuffix=suffix,
                     range=[min(lo, 0) - (span * .28 if lo < 0 else 0), max(hi, 0) + span * .28])
    return tidy(fig, height=max(320, 34 * len(d) + 90), legend_top=False)


def vs_previous(cur: pd.DataFrame, prev: pd.DataFrame, col: str, title: str, scale=1.0):
    """This period (solid) on top of the previous period of the same length (dashed),
    lined up day by day: the gap between them is what the % change measures."""
    a = cur.groupby("day")[col].sum().sort_index() * scale
    b = prev.groupby("day")[col].sum().sort_index() * scale
    days = pd.date_range(start, end)
    a = a.reindex(days, fill_value=0)
    b = b.reindex(pd.date_range(prev_start, start - timedelta(days=1)), fill_value=0)
    fig = px.line(title=title)
    fig.add_scatter(x=days, y=b.values, name="Previous period", mode="lines",
                    line=dict(color=FLAT, dash="dash", width=2),
                    customdata=b.index.strftime("%d %b"), hovertemplate="%{customdata}: %{y:,.0f}<extra>Previous</extra>")
    fig.add_scatter(x=days, y=a.values, name="This period", mode="lines+markers" if len(days) <= 31 else "lines",
                    line=dict(color="#2563eb", width=3), fill="tonexty", fillcolor="rgba(37,99,235,.08)",
                    hovertemplate="%{x|%d %b}: %{y:,.0f}<extra>This period</extra>")
    fig.update_yaxes(title=None, rangemode="tozero")
    return tidy(fig, height=340)


def weekly_if_long(df: pd.DataFrame, by: list[str], cols: list[str]):
    """Group into weeks for periods over 28 days, so long charts stay readable."""
    d = df.copy()
    d["day"] = pd.to_datetime(d.day)
    if n_days > 28:
        return d.groupby(by + [pd.Grouper(key="day", freq="W-MON", label="left", closed="left")])[cols] \
                .sum().reset_index(), "Weekly"
    return d.groupby(by + ["day"])[cols].sum().reset_index(), "Daily"


# ============================================================================
# Edit mode: correct any stored number by hand (hidden; see the gesture below)
# ============================================================================
GESTURE = """
<style>.st-key-edit_toggle,.st-key-uimode_toggle{display:none}</style>
<script>
(function () {
  if (window.__ytEditGesture) return;
  window.__ytEditGesture = true;
  const press = (k) => { const b = document.querySelector('.st-key-' + k + ' button'); if (b) b.click(); };
  const toggle = () => press('edit_toggle');
  // Numbers: Ctrl+Shift+E, or triple-click the "YouTube Tracker" title in the sidebar.
  // Look (UI edit mode): Alt+Shift+U (Ctrl+Shift+U is Edge's Read aloud).
  document.addEventListener('keydown', e => {
    if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'e') { e.preventDefault(); toggle(); }
    if (e.altKey && e.shiftKey && !e.ctrlKey && e.code === 'KeyU') { e.preventDefault(); press('uimode_toggle'); }
  });
  document.addEventListener('click', e => {
    if (e.detail === 3 && e.target.closest('[data-testid="stSidebar"] h2')) {
      window.getSelection().removeAllRanges(); toggle();
    }
  });
})();
</script>
"""

COL_LABELS = {
    "views": "Views", "minutes_watched": "Watch minutes", "avg_view_duration_s": "Avg view duration (s)",
    "avg_view_percentage": "Avg % viewed", "subscribers_gained": "Subs gained", "subscribers_lost": "Subs lost",
    "likes": "Likes", "comments": "Comments", "shares": "Shares", "impressions": "Impressions", "ctr": "CTR %",
    "subscribers": "Subscribers", "video_count": "Videos", "day": "Day", "key": "Item", "source": "Source",
    "captured_at": "Taken at",
}


def edit_box(title: str, tbl: str, df: pd.DataFrame, keys: list[str], cols: list[str],
             show: dict | None = None, key: str = "") -> None:
    """In edit mode: an editable grid of the stored rows behind what is on screen.
    Saved numbers replace the stored ones, so every total, %, chart and report recalculates,
    and they stay after the next daily run."""
    if not st.session_state.get("edit_mode"):
        return
    from tracker import edits
    cols = [c for c in cols if c in df and c in edits.EDITABLE[tbl]]
    with st.expander(f"✏️ Edit numbers: {title}"):
        if df.empty or not cols:
            st.caption("Nothing stored to edit here.")
            return
        base = df[keys + cols].reset_index(drop=True)
        grid = base.drop(columns=[k for k in keys if k in ("channel_id", "video_id", "window_days", "dim")])
        extra = []
        for name, series in (show or {}).items():  # read-only helper columns, e.g. channel name
            grid.insert(len(extra), name, list(series))
            extra.append(name)
        grid = grid.rename(columns=COL_LABELS)
        with st.form(f"edit_{tbl}_{key}"):
            out = st.data_editor(grid, hide_index=True, width="stretch", num_rows="fixed",
                                 disabled=extra + [COL_LABELS.get(k, k) for k in keys],
                                 height=min(38 * len(grid) + 40, 420))
            if st.form_submit_button("Save changes", type="primary"):
                changes = []
                for c in cols:
                    old, new = base[c], out[COL_LABELS.get(c, c)]
                    for i in range(len(base)):
                        o, n = old.iloc[i], new.iloc[i]
                        if (pd.isna(o) and pd.isna(n)) or (not pd.isna(o) and not pd.isna(n) and float(o) == float(n)):
                            continue
                        k = {kc: (v.item() if hasattr(v, "item") else v) for kc, v in base.loc[i, keys].items()}
                        changes.append((tbl, k, c, None if pd.isna(n) else float(n)))
                if changes:
                    edits.save(changes)
                    st.cache_data.clear()
                    st.session_state.flash = f"Saved {len(changes)} change{'s' if len(changes) > 1 else ''}."
                    st.rerun()
                else:
                    st.info("No changes.")


def editing() -> bool:
    return bool(st.session_state.get("edit_mode"))


def overrides(scope: str) -> dict:
    from tracker import edits
    return edits.get_display(scope)


def metric(where, scope: str, label: str, value, delta=None, **kw):
    """st.metric whose number and change can be typed over in edit mode.
    A typed value applies to this screen and period only."""
    from tracker import edits
    ov = overrides(scope)
    v, d = ov.get(f"{label}|value", value), ov.get(f"{label}|delta", delta)
    where.metric(label, v, d, **kw)
    if not editing():
        return
    with where.popover("✏️", help=f"Type over “{label}”"):
        with st.form(f"m_{scope}_{label}"):
            nv = st.text_input(label, value=str(v), help=f"Calculated: {value}")
            nd = st.text_input("Change vs previous", value="" if d is None else str(d),
                               help=f"Calculated: {delta or '—'}. Write e.g. +5.2% or -120.")
            a, b = st.columns(2)
            if a.form_submit_button("Save", type="primary"):
                edits.set_display(scope, {f"{label}|value": None if nv.strip() == str(value) else nv.strip(),
                                          f"{label}|delta": None if nd.strip() == str(delta or "") else nd.strip()})
                st.rerun()
            if b.form_submit_button("Reset"):
                edits.set_display(scope, {f"{label}|value": None, f"{label}|delta": None})
                st.rerun()


def _parse(text, like):
    """Typed text back to the column's type (numbers may have commas, % or +)."""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None
    if pd.api.types.is_numeric_dtype(like):
        try:
            return float(str(text).replace(",", "").replace("%", "").replace("+", ""))
        except ValueError:
            return text
    return text


def with_overrides(scope: str, name: str, df: pd.DataFrame, label_col: str) -> pd.DataFrame:
    """Apply typed-over cells ('<table>|<row label>|<column>') to a shown table."""
    ov = {k: v for k, v in overrides(scope).items() if k.startswith(name + "|")}
    if not ov or df.empty:
        return df
    df = df.copy()
    pos = {str(lbl): i for i, lbl in enumerate(df[label_col])}
    for k, v in ov.items():
        row, col = k[len(name) + 1:].rsplit("|", 1)  # row labels (video titles) may contain "|"
        if row in pos and col in df:
            val = _parse(v, df[col])
            if isinstance(val, str) and pd.api.types.is_numeric_dtype(df[col]):
                continue
            df.iloc[pos[row], df.columns.get_loc(col)] = val
    return df


def _same(a, b) -> bool:
    if pd.isna(a) and pd.isna(b):
        return True
    if pd.isna(a) or pd.isna(b):
        return False
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a) == str(b)


LINK_TEXT = r"^[^#]*#(.*)$"  # a video link shows the title written after '#'


def video_link(video_id, title) -> str:
    """Link to this dashboard's page for one video; a link column shows just the title."""
    return f"/?video={video_id}#{title}"


def link_col(label: str = "Video", **kw):
    return st.column_config.LinkColumn(label, display_text=LINK_TEXT, width="large", **kw)


def linked(df: pd.DataFrame, col: str, ids) -> pd.DataFrame:
    """Turn a title column into links to each video's page."""
    df = df.copy()
    df[col] = [video_link(i, t) if isinstance(i, str) and i else t for i, t in zip(ids, df[col])]
    return df


def show_table(where, scope: str, name: str, calc: pd.DataFrame, label_col: str, style=None,
               links: dict | None = None, **kw) -> pd.DataFrame:
    """Show a table whose cells can be typed over in edit mode. `calc` is the calculated table;
    `style(df)` optionally returns a Styler for normal mode. Returns the table as shown
    (typed-over cells applied), so charts built from it match.
    `links`: title -> video_id; outside edit mode those titles open the video's page."""
    df = with_overrides(scope, name, calc, label_col)
    if not editing():
        shown_df = df
        if links:
            shown_df = linked(df, label_col, [links.get(t) for t in df[label_col]])
            kw["column_config"] = {**kw.get("column_config", {}), label_col: link_col(label_col)}
        where.dataframe(style(shown_df) if style else shown_df, **kw)
        return df
    from tracker import edits
    with where.form(f"t_{scope}_{name}"):
        st.caption("✏️ Type over any cell, then **Save table**. Clear a cell to go back to the calculated number.")
        out = st.data_editor(df, num_rows="fixed", disabled=[label_col], **kw)
        if st.form_submit_button("Save table", type="primary"):
            vals = {}
            for col in df.columns:
                if col == label_col:
                    continue
                for i in range(len(df)):
                    new = out[col].iloc[i]
                    if _same(new, df[col].iloc[i]):
                        continue
                    item = f"{name}|{df[label_col].iloc[i]}|{col}"
                    vals[item] = None if (pd.isna(new) or _same(new, calc[col].iloc[i])) else str(new)
            if vals:
                edits.set_display(scope, vals)
            st.rerun()
    return df


EDIT_DAILY_COLS = ["views", "minutes_watched", "subscribers_gained", "subscribers_lost", "avg_view_duration_s",
                   "impressions", "ctr", "likes", "comments", "shares"]


def latest_snapshots(ids) -> pd.DataFrame:
    ids = tuple(ids)
    return q(f"""SELECT s.* FROM channel_snapshots s
                 JOIN (SELECT channel_id, MAX(captured_at) m FROM channel_snapshots GROUP BY channel_id) x
                   ON x.channel_id = s.channel_id AND x.m = s.captured_at
                 WHERE s.channel_id IN ({','.join('?' * len(ids))})""", ids)


# ============================================================================
# Channels + sidebar
# ============================================================================
channels = q("""
SELECT ch.channel_id, ch.title, COALESCE(s.subscribers, 0) AS subscribers, COALESCE(s.video_count, 0) AS videos,
       COALESCE((SELECT SUM(views) FROM channel_daily d WHERE d.channel_id = ch.channel_id), 0) AS views
FROM channels ch
LEFT JOIN channel_snapshots s ON s.channel_id = ch.channel_id
  AND s.captured_at = (SELECT MAX(captured_at) FROM channel_snapshots x WHERE x.channel_id = ch.channel_id)
ORDER BY subscribers DESC, ch.title
""")


def excluded_ids() -> set[str]:
    """Channels left out of the analysis (excluded_channels.json); still collected."""
    import json
    from tracker.config import ROOT
    try:
        return {c["id"] for c in json.loads((ROOT / "excluded_channels.json").read_text(encoding="utf-8"))["channels"]}
    except (OSError, ValueError, KeyError):
        return set()


channels = channels[~channels.channel_id.isin(excluded_ids())].reset_index(drop=True)
if channels.empty:
    st.title("YouTube Tracker")
    st.info("No channels yet. Run `python -m tracker add-channel`, then `python -m tracker collect --days 365`.")
    st.stop()

title_by_id = dict(zip(channels.channel_id, channels.title))
last_day = q("SELECT MAX(day) AS d FROM channel_daily WHERE views > 0").d[0]

with st.sidebar:
    st.header("YouTube Tracker")
    view = st.radio("View", ["All channels", "Single channel", "Teachers", "Competitors", "Daily report"])
    # Periods end on the last day YouTube has data for, so "Last 7 days" really has 7 days.
    end = date.fromisoformat(last_day) if last_day else date.today()
    period = "Last 28 days"
    custom = False
    if view != "Daily report":
        period = st.radio("Period", ["Last 7 days", "Last 28 days", "Last 90 days", "Last 365 days", "Custom"],
                          index=1)
    if period == "Custom":
        custom = True
        picked = st.date_input("From – to", value=(end - timedelta(days=27), end), max_value=end,
                               format="DD/MM/YYYY")
        if len(picked) < 2:
            st.caption("Pick an end date too.")
            st.stop()
        start, end = picked
        n_days = (end - start).days + 1
        period = f"{start:%d %b %Y} to {end:%d %b %Y}"
    else:
        n_days = int(period.split()[1])
        start = end - timedelta(days=n_days - 1)

    is_empty = (channels.views == 0) & (channels.videos == 0)
    show_empty = False
    if view != "Daily report":
        show_empty = st.checkbox(f"Show empty channels ({int(is_empty.sum())})", value=False)
    shown = channels if show_empty else channels[~is_empty]
    if shown.empty:
        shown = channels

    channel_id = None
    if view == "Single channel":
        label = {r.channel_id: f"{r.title}  ·  {int(r.subscribers):,} subs" for r in shown.itertuples()}
        channel_id = st.selectbox("Channel", shown.channel_id, format_func=label.get)

    if st.button("Refresh data"):
        st.cache_data.clear()
        st.rerun()
    if last_day:
        st.caption(f"Analytics up to **{last_day}**. YouTube reports with a 2-3 day delay, "
                   "so periods end on that day.")

    # Hidden edit-mode switch: clicked by the gesture script, never shown
    if st.button("edit", key="edit_toggle"):
        st.session_state.edit_mode = not st.session_state.get("edit_mode", False)
    if st.button("ui", key="uimode_toggle"):
        st.session_state.ui_mode = not st.session_state.get("ui_mode", False)
    st.html(GESTURE, unsafe_allow_javascript=True)
    if st.session_state.get("flash"):
        st.toast(st.session_state.pop("flash"))
    rename_slot = None
    if st.session_state.get("ui_mode"):
        with ui_text.off():
            st.info("🎨 **UI edit mode.** Double-click any text to rename it. Hover a chart, card or table "
                    "and click 🗑 Hide. Click a slice, bar or legend entry to hide just that part. "
                    "Alt+Shift+U turns it off.")
            ui_slot = st.container()
            rename_slot = st.container()
    if st.session_state.get("edit_mode"):
        from tracker import edits as _edits
        done = _edits.all_edits()
        st.info("✏️ **Edit mode.** Click ✏️ under a card to type over it; tables become editable. "
                "*Edit numbers* boxes fix the stored data (charts follow). Same gesture turns it off.")
        if done:
            with st.expander(f"Edited numbers ({len(done)})"):
                ed = pd.DataFrame(done)
                ed["undo"] = False
                ed = st.data_editor(ed[["undo", "tbl", "keys", "col", "original", "value", "edited_at"]],
                                    hide_index=True, disabled=["tbl", "keys", "col", "original", "value", "edited_at"],
                                    column_config={"undo": st.column_config.CheckboxColumn("Undo"),
                                                   "tbl": "Table", "keys": "Row", "col": "Field",
                                                   "original": "Was", "value": "Now", "edited_at": "When (UTC)"},
                                    key="undo_grid")
                picked = ed[ed["undo"]]
                if st.button("Undo ticked", disabled=picked.empty):
                    _edits.undo(list(zip(picked.tbl, picked["keys"], picked.col)))
                    st.cache_data.clear()
                    st.rerun()
        if rename_slot is None:
            rename_slot = st.container()  # filled at the end of the run, once every text on screen is known
        n_changes = _edits.count_all()
        with st.popover(f"↺ Reset to defaults ({n_changes})", disabled=not n_changes, width="stretch"):
            st.warning(f"This removes all {n_changes} hand changes and shows YouTube's numbers again "
                       "everywhere: edited data, typed-over cards, table cells and report cells. "
                       "Leads and Achievement of the Day are kept.")
            if st.button("Yes, reset everything", type="primary"):
                _edits.reset_all()
                st.cache_data.clear()
                st.session_state.flash = "Reset done: showing YouTube's numbers."
                st.rerun()
        typed = _edits.all_display()
        if typed:
            with st.expander(f"Typed-over cards and cells ({len(typed)})"):
                ty = pd.DataFrame(typed)
                ty["undo"] = False
                ty = st.data_editor(ty[["undo", "scope", "item", "value", "edited_at"]], hide_index=True,
                                    disabled=["scope", "item", "value", "edited_at"],
                                    column_config={"undo": st.column_config.CheckboxColumn("Undo"),
                                                   "scope": "Screen", "item": "Number", "value": "Shown as",
                                                   "edited_at": "When (UTC)"}, key="undo_display")
                picked = ty[ty["undo"]]
                if st.button("Undo ticked", disabled=picked.empty, key="undo_display_btn"):
                    for s, it in zip(picked.scope, picked["item"]):
                        _edits.set_display(s, {it: None})
                    st.rerun()

prev_start = start - timedelta(days=n_days)
ui_text.set_screen(view)  # hidden items are remembered per screen


@st.cache_data(ttl=3600, show_spinner="Fetching this period from YouTube…")
def live_lists(cid: str, s: date, e: date):
    from tracker.collect import live_window_lists
    return live_window_lists(cid, s, e)


def window_rows(cid: str, kind: str) -> pd.DataFrame:
    """Per-period lists. Preset periods are stored by the daily run;
    a custom period is fetched live from YouTube (cached for 1 hour)."""
    if not custom:
        if kind == "videos":
            return q("SELECT * FROM video_window WHERE channel_id=? AND window_days=?", (cid, n_days))
        return q("SELECT * FROM window_list WHERE channel_id=? AND window_days=? AND dim=? ORDER BY rank",
                 (cid, n_days, kind))
    try:
        vids, search, cities = live_lists(cid, start, end)
    except Exception as e:  # no token / network: show the message, keep the page working
        st.warning(f"Couldn't fetch this period from YouTube: {e}")
        return pd.DataFrame()
    rows = {"videos": vids, "search": search, "city": cities}[kind]
    return pd.DataFrame(rows or [])


def split_periods(df: pd.DataFrame):
    df = df.copy()
    df["day"] = pd.to_datetime(df["day"])
    cur = df[df.day >= pd.Timestamp(start)]
    prev = df[df.day < pd.Timestamp(start)]
    return cur, prev


def pct(a, b, complete=True):
    # NaN (not None) so table columns stay numeric and show blank instead of "None"
    return float("nan") if not (b and complete) else (a - b) / b * 100


def delta_str(a, b, complete=True):
    p = pct(a, b, complete)
    return None if pd.isna(p) else f"{p:+.1f}%"


# ============================================================================
# View 1: all channels
# ============================================================================
def group_of() -> dict:
    """channel_id -> Daily report column (NEET / Class 12 / Foundation 9 & 10)."""
    from tracker import report as rpt
    try:
        return {c["id"]: g for g, chans in rpt.load_groups().items() for c in chans}
    except Exception:
        return {}


def all_channels_view():
    st.title("All channels")
    st.caption(f"{start:%d %b %Y} to {end:%d %b %Y} · % changes compare with the {n_days} "
               f"day{'s' if n_days > 1 else ''} before ({prev_start:%d %b} to {start - timedelta(days=1):%d %b}). "
               "Green = up, red = down, grey = within ±5%.")
    ids = tuple(shown.channel_id)
    marks = ",".join("?" * len(ids))

    daily = q(f"SELECT * FROM channel_daily WHERE channel_id IN ({marks}) AND day BETWEEN ? AND ?",
              ids + (prev_start.isoformat(), end.isoformat()))
    cur, prev = split_periods(daily)
    prev_complete = prev.day.nunique() >= 0.9 * n_days
    by_day = cur.groupby("day")[["views", "minutes_watched", "subscribers_gained", "subscribers_lost"]].sum()

    # ---- Network totals, each with its trend line
    sc = f"all|{start}|{end}"
    k1, k2, k3, k4 = st.columns(4)
    metric(k1, sc, "Total subscribers", f"{int(shown.subscribers.sum()):,}", border=True)
    v, vp = cur.views.sum(), prev.views.sum()
    metric(k2, sc, "Views", f"{int(v):,}", delta_str(v, vp, prev_complete), border=True,
           chart_data=by_day.views.tolist(), chart_type="area", delta_description="vs previous period")
    h, hp = cur.minutes_watched.sum() / 60, prev.minutes_watched.sum() / 60
    metric(k3, sc, "Watch hours", f"{h:,.0f}", delta_str(h, hp, prev_complete), border=True,
           chart_data=(by_day.minutes_watched / 60).tolist(), chart_type="area",
           delta_description="vs previous period")
    sg = int(cur.subscribers_gained.sum())
    sg_p = int(prev.subscribers_gained.sum())
    metric(k4, sc, "Subscribers gained", f"{sg:,}", f"{sg - sg_p:+,}" if prev_complete else None, border=True,
           chart_data=by_day.subscribers_gained.tolist(), chart_type="bar",
           delta_description="vs previous period")

    # ---- This period vs the previous one
    c1, c2 = st.columns([3, 2])
    c1.plotly_chart(vs_previous(cur, prev, "views", "Views per day: this period vs previous"), width="stretch")
    grp = group_of()
    gv = cur.assign(group=cur.channel_id.map(grp).fillna("Not in report")).groupby("group").views.sum()
    gv = gv[gv > 0].reset_index()
    if not gv.empty:
        fig = px.pie(gv, names="group", values="views", hole=.55, title="Share of views by report column",
                     color="group", color_discrete_map=GROUP_COLORS)
        fig.update_traces(textinfo="percent+label", textposition="outside", sort=False)
        c2.plotly_chart(tidy(fig, height=340, legend_top=False).update_layout(showlegend=False), width="stretch")

    # ---- Per-channel table
    cur = cur.assign(avd_w=cur.avg_view_duration_s * cur.views,
                     clicks=cur.ctr * cur.impressions / 100)
    g = cur.groupby("channel_id").agg(
        views=("views", "sum"), minutes=("minutes_watched", "sum"),
        gained=("subscribers_gained", "sum"), lost=("subscribers_lost", "sum"),
        avd_w=("avd_w", "sum"))
    g["impressions"] = cur.groupby("channel_id").impressions.sum(min_count=1)
    g["clicks"] = cur.groupby("channel_id").clicks.sum(min_count=1)
    gp = prev.groupby("channel_id").agg(views_prev=("views", "sum"), minutes_prev=("minutes_watched", "sum"))
    t = shown.set_index("channel_id")[["title", "subscribers"]].join(g).join(gp).fillna(
        {"views": 0, "minutes": 0, "gained": 0, "lost": 0, "views_prev": 0, "minutes_prev": 0})

    fmt = q(f"SELECT channel_id, key, SUM(views) AS views FROM daily_breakdown "
            f"WHERE dim='format' AND channel_id IN ({marks}) AND day BETWEEN ? AND ? GROUP BY channel_id, key",
            ids + (start.isoformat(), end.isoformat()))
    if not fmt.empty:
        piv = fmt.pivot(index="channel_id", columns="key", values="views").fillna(0)
        tot = piv.sum(axis=1).replace(0, pd.NA)
        t["shorts_pct"] = (piv.get("shorts", 0) / tot * 100).astype(float)
        t["live_pct"] = (piv.get("liveStream", 0) / tot * 100).astype(float)

    total_views = t.views.sum()
    table = pd.DataFrame({
        "Channel": t.title,
        "Column": t.index.map(lambda c: grp.get(c, "—")),
        "Subscribers": t.subscribers,
        "Views": t.views,
        "Views Δ": [pct(a, b, prev_complete) for a, b in zip(t.views, t.views_prev)],
        "Share of views": t.views / total_views * 100 if total_views else 0,
        "Watch hours": t.minutes / 60,
        "Watch hours Δ": [pct(a, b, prev_complete) for a, b in zip(t.minutes, t.minutes_prev)],
        "Subs gained": t.gained,
        "Avg view duration": [dur(a / v) if v else "–" for a, v in zip(t.avd_w.fillna(0), t.views)],
        "Shorts % of views": t.get("shorts_pct"),
        "Live % of views": t.get("live_pct"),
        "Impressions": t.impressions,
        "CTR %": t.clicks / t.impressions * 100,
    }).sort_values("Views", ascending=False)
    waiting = table["Impressions"].isna().all()
    if waiting:
        table = table.drop(columns=["Impressions", "CTR %"])

    st.subheader("Channels")
    table = show_table(st, sc, "channels", table, "Channel",
                       style=lambda d: color_changes(d, ["Views Δ", "Watch hours Δ"], []),
                       hide_index=True, width="stretch", height=min(38 * len(table) + 40, 620), column_config={
        "Subscribers": st.column_config.NumberColumn(format="localized"),
        "Views": st.column_config.NumberColumn(format="localized"),
        "Views Δ": st.column_config.NumberColumn(format="%+.1f%%", help="vs the previous period of the same length"),
        "Share of views": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100,
                                                          help="This channel's part of all views in the period"),
        "Watch hours": st.column_config.NumberColumn(format="localized"),
        "Watch hours Δ": st.column_config.NumberColumn(format="%+.1f%%"),
        "Subs gained": st.column_config.NumberColumn(format="localized"),
        "Shorts % of views": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100),
        "Live % of views": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100),
        "Impressions": st.column_config.NumberColumn(format="localized"),
        "CTR %": st.column_config.NumberColumn(format="%.2f%%"),
    })
    if waiting:
        st.caption(f"Impressions and CTR: {WAITING}")

    # ---- Who went up, who went down
    c1, c2 = st.columns(2)
    if prev_complete:
        min_prev = c1.number_input(
            "Show channels with at least this many views in the previous period", min_value=0, value=100,
            step=50, key="min_prev_channel",
            help="Tiny channels give silly % changes (3 → 30 views = +900%). Raise this to hide them.")
        ch = table[(t.loc[table.index, "views_prev"] >= min_prev).values]
        if ch.empty:
            c1.info("No channel had that many views in the previous period. Lower the number.")
        else:
            c1.plotly_chart(change_bars(ch, "Channel", "Views Δ", "Views change vs previous period"),
                            width="stretch")
    else:
        c1.info("Not enough data for the previous period to compare.")
    subs = table[table["Subs gained"] != 0]
    c2.plotly_chart(change_bars(subs, "Channel", "Subs gained", "Subscribers gained", fmt=",.0f", suffix=""),
                    width="stretch")

    trending_section(list(shown.channel_id), "all", many_channels=True)

    # ---- Where the views come from
    if not fmt.empty:
        f = fmt[fmt["views"] > 0].assign(format=fmt["key"].map(fmt_label), channel=fmt.channel_id.map(title_by_id))
        fig = px.bar(f, x="views", y="channel", color="format", orientation="h",
                     title="Views by channel and format", category_orders={"format": FORMAT_ORDER},
                     color_discrete_map=FORMAT_COLORS)
        fig.update_yaxes(categoryorder="total ascending", title=None)
        st.plotly_chart(tidy(fig, height=max(320, 30 * f.channel.nunique() + 110)), width="stretch")

    if st.session_state.get("edit_mode"):
        dd = daily.sort_values(["day", "channel_id"], ascending=[False, True])
        edit_box("daily numbers per channel (this and the previous period)", "channel_daily", dd,
                 ["channel_id", "day"], EDIT_DAILY_COLS, show={"Channel": dd.channel_id.map(title_by_id)}, key="all")
        snaps = latest_snapshots(ids)
        edit_box("channel totals (latest snapshot; the next daily run takes a new one)", "channel_snapshots",
                 snaps, ["channel_id", "captured_at"],
                 ["subscribers", "views", "video_count"], show={"Channel": snaps.channel_id.map(title_by_id)},
                 key="all")



# ============================================================================
# View 2: single channel
# ============================================================================
def overview_tab(cid):
    daily = q("SELECT * FROM channel_daily WHERE channel_id=? AND day BETWEEN ? AND ? ORDER BY day",
              (cid, prev_start.isoformat(), end.isoformat()))
    cur, prev = split_periods(daily)
    prev_complete = prev.day.nunique() >= 0.9 * n_days
    snap = q("SELECT subscribers FROM channel_snapshots WHERE channel_id=? ORDER BY captured_at DESC LIMIT 1", (cid,))

    st.caption(f"% changes compare with the {n_days} day{'s' if n_days > 1 else ''} before "
               f"({prev_start:%d %b} to {start - timedelta(days=1):%d %b}).")
    v, vp = cur.views.sum(), prev.views.sum()
    sg = int(cur.subscribers_gained.sum())
    sg_p = int(prev.subscribers_gained.sum())
    sc = f"ch|{cid}|{start}|{end}"
    k1, k2, k3, k4 = st.columns(4)
    if not snap.empty:
        metric(k1, sc, "Subscribers", f"{int(snap.subscribers[0] or 0):,}", border=True,
               help="Total now (YouTube rounds this to 3 digits)")
    metric(k2, sc, "Views", f"{int(v):,}", delta_str(v, vp, prev_complete), border=True,
           chart_data=cur.views.tolist(), chart_type="area", delta_description="vs previous period")
    h, hp = cur.minutes_watched.sum() / 60, prev.minutes_watched.sum() / 60
    metric(k3, sc, "Watch hours", f"{h:,.0f}", delta_str(h, hp, prev_complete), border=True,
           chart_data=(cur.minutes_watched / 60).tolist(), chart_type="area", delta_description="vs previous period")
    metric(k4, sc, "Subscribers gained", f"{sg:,}", f"{sg - sg_p:+,}" if prev_complete else None, border=True,
           chart_data=cur.subscribers_gained.tolist(), chart_type="bar",
           delta_description="vs previous period")

    k5, k6, k7, k8 = st.columns(4)
    if cur.impressions.notna().any():
        imp = cur.impressions.sum()
        # Reach reports only go back a few weeks: compare only if the previous period has them too
        imp_prev_ok = prev.impressions.notna().sum() >= 0.9 * n_days
        metric(k5, sc, "Impressions", f"{int(imp):,}", delta_str(imp, prev.impressions.sum(), imp_prev_ok),
               border=True, chart_data=cur.impressions.fillna(0).tolist(), chart_type="area")
        metric(k6, sc, "CTR", f"{(cur.ctr * cur.impressions).sum() / imp:.1f}%" if imp else "–", border=True)
    else:
        metric(k5, sc, "Impressions", "Waiting", help=WAITING, border=True)
        metric(k6, sc, "CTR", "Waiting", help=WAITING, border=True)
    avd, avd_p = ((cur.avg_view_duration_s * cur.views).sum() / v if v else None,
                  (prev.avg_view_duration_s * prev.views).sum() / vp if vp else None)
    metric(k7, sc, "Avg view duration", dur(avd) if avd else "–",
           delta_str(avd, avd_p, prev_complete) if avd and avd_p else None, border=True)
    s1k = cur.subscribers_gained.sum() / v * 1000 if v else None
    s1k_p = prev.subscribers_gained.sum() / vp * 1000 if vp else None
    metric(k8, sc, "Subscribers per 1,000 views", f"{s1k:.1f}" if s1k is not None else "–",
           delta_str(s1k, s1k_p, prev_complete) if s1k and s1k_p else None, border=True,
           help="How well views turn into subscribers")

    if cur.empty:
        st.warning("No analytics for this period yet.")
        overview_edits(cid, daily)
        return

    st.plotly_chart(vs_previous(cur, prev, "views", "Views per day: this period vs previous"), width="stretch")
    c1, c2 = st.columns(2)
    c1.plotly_chart(vs_previous(cur, prev, "minutes_watched", "Watch hours per day: this period vs previous",
                                scale=1 / 60), width="stretch")

    # Subscribers gained per day
    fig = px.bar(title="Subscribers gained per day")
    fig.add_bar(x=cur.day, y=cur.subscribers_gained, name="Gained", marker_color=UP)
    c2.plotly_chart(tidy(fig, height=340), width="stretch")

    traffic = q("SELECT source, SUM(views) AS views FROM traffic_daily WHERE channel_id=? AND day BETWEEN ? AND ? "
                "GROUP BY source ORDER BY views DESC", (cid, start.isoformat(), end.isoformat()))
    traffic_p = q("SELECT source, SUM(views) AS prev FROM traffic_daily WHERE channel_id=? AND day BETWEEN ? AND ? "
                  "GROUP BY source", (cid, prev_start.isoformat(), (start - timedelta(days=1)).isoformat()))
    if not traffic.empty:
        tr = traffic.merge(traffic_p, on="source", how="left")
        tr = tr[tr.views > 0]
        tr["name"] = tr.source.map(TRAFFIC_LABELS).fillna(tr.source.str.replace("_", " ").str.title())
        tr["share"] = tr.views / tr.views.sum() * 100
        tr["change"] = [pct(a, b, prev_complete) for a, b in zip(tr.views, tr.prev.fillna(0))]
        c1, c2 = st.columns(2)
        fig = px.bar(tr.head(10), x="views", y="name", orientation="h", title="Where views come from",
                     text=tr.head(10).share.map(lambda s: f"{s:.0f}%"))
        fig.update_traces(marker_color="#2563eb", textposition="outside", cliponaxis=False)
        fig.update_yaxes(categoryorder="total ascending", title=None)
        c1.plotly_chart(tidy(fig, height=380, legend_top=False), width="stretch")
        if prev_complete:
            min_prev = c2.number_input(
                "Show sources with at least this many views in the previous period", min_value=0, value=50,
                step=10, key=f"min_prev_src_{cid}",
                help="Small sources give silly % changes (2 → 20 views = +900%). Raise this to hide them.")
            big = tr[tr.prev.fillna(0) >= min_prev].head(10)
            if big.empty:
                c2.info("No source had that many views in the previous period. Lower the number.")
            else:
                c2.plotly_chart(change_bars(big, "name", "change", "Change by source vs previous period"),
                                width="stretch")
    if cur.impressions.notna().any():
        c1, c2 = st.columns(2)
        c1.plotly_chart(tidy(px.line(cur, x="day", y="impressions", title="Daily impressions")), width="stretch")
        c2.plotly_chart(tidy(px.line(cur, x="day", y="ctr", title="Daily CTR (%)")), width="stretch")
    overview_edits(cid, daily)


def overview_edits(cid, daily):
    if not st.session_state.get("edit_mode"):
        return
    edit_box("daily numbers (this and the previous period)", "channel_daily",
             daily.sort_values("day", ascending=False), ["channel_id", "day"], EDIT_DAILY_COLS, key=cid)
    edit_box("channel totals (latest snapshot; the next daily run takes a new one)", "channel_snapshots",
             latest_snapshots([cid]), ["channel_id", "captured_at"], ["subscribers", "views", "video_count"], key=cid)
    tr = q("SELECT * FROM traffic_daily WHERE channel_id=? AND day BETWEEN ? AND ? ORDER BY day DESC, views DESC",
           (cid, prev_start.isoformat(), end.isoformat()))
    edit_box("views by traffic source per day", "traffic_daily", tr, ["channel_id", "day", "source"],
             ["views", "minutes_watched"], key=cid)


def formats_tab(cid):
    df = q("SELECT day, key, views, minutes_watched, subscribers_gained FROM daily_breakdown "
           "WHERE channel_id=? AND dim='format' AND day BETWEEN ? AND ? ORDER BY day",
           (cid, start.isoformat(), end.isoformat()))
    if df.empty:
        st.info("No format data yet. It is filled by the next `collect` run.")
        return
    df["format"] = df.key.map(fmt_label)
    tot = df.groupby("format").agg(views=("views", "sum"), minutes=("minutes_watched", "sum"),
                                   subs=("subscribers_gained", "sum")).reindex(FORMAT_ORDER).dropna(how="all")
    tot = tot[(tot.views > 0) | (tot.subs > 0)]
    tv = tot.views.sum()
    table = pd.DataFrame({
        "Format": tot.index,
        "Views": tot.views,
        "Share of views": tot.views / tv * 100 if tv else None,
        "Watch hours": tot.minutes / 60,
        "Avg minutes per view": (tot.minutes / tot.views.where(tot.views > 0)),
        "Subscribers gained": tot.subs,
        "Subs per 1,000 views": tot.subs / tot.views.where(tot.views > 0) * 1000,
    })
    show_table(st, f"fmt|{cid}|{start}|{end}", "formats", table, "Format",
               hide_index=True, width="stretch", column_config={
        "Views": st.column_config.NumberColumn(format="localized"),
        "Share of views": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100),
        "Watch hours": st.column_config.NumberColumn(format="localized"),
        "Avg minutes per view": st.column_config.NumberColumn(format="%.1f"),
        "Subscribers gained": st.column_config.NumberColumn(format="localized"),
        "Subs per 1,000 views": st.column_config.NumberColumn(format="%.1f"),
    })
    st.caption("'Other' is activity not tied to a video, e.g. people subscribing from the channel page.")

    # Same three numbers side by side per format: what each format brings in
    vids = tot.drop(index=FORMAT_LABELS["creatorContentTypeUnspecified"], errors="ignore").reset_index()
    vids = vids[vids.views > 0].assign(watch_hours=lambda x: x.minutes / 60,
                                       per_view=lambda x: x.minutes / x.views,
                                       subs_1k=lambda x: x.subs / x.views * 1000)
    if not vids.empty:
        c = st.columns(3)
        for col, (y, ttl, f) in zip(c, [("views", "Views", ",.0f"),
                                        ("per_view", "Minutes watched per view", ".1f"),
                                        ("subs_1k", "Subscribers per 1,000 views", ".1f")]):
            fig = px.bar(vids, x="format", y=y, color="format", title=ttl, color_discrete_map=FORMAT_COLORS,
                         text=vids[y].map(lambda v: format(v, f)))
            fig.update_traces(textposition="outside", cliponaxis=False)
            fig.update_yaxes(title=None, showticklabels=False)
            col.plotly_chart(tidy(fig, height=300, legend_top=False).update_layout(showlegend=False),
                             width="stretch")

    if st.session_state.get("edit_mode"):
        raw = q("SELECT * FROM daily_breakdown WHERE channel_id=? AND dim='format' AND day BETWEEN ? AND ? "
                "ORDER BY day DESC, key", (cid, start.isoformat(), end.isoformat()))
        edit_box("views by format per day", "daily_breakdown", raw, ["channel_id", "day", "dim", "key"],
                 ["views", "minutes_watched", "subscribers_gained"],
                 show={"Format": raw.key.map(fmt_label)}, key=cid)

    d = df[df.format != FORMAT_LABELS["creatorContentTypeUnspecified"]].copy()
    d["day"] = pd.to_datetime(d.day)
    if n_days > 28:
        d = d.groupby(["format", pd.Grouper(key="day", freq="W-MON", label="left", closed="left")]) \
             [["views", "minutes_watched", "subscribers_gained"]].sum().reset_index()
        unit = "Weekly"
    else:
        unit = "Daily"
    c1, c2 = st.columns(2)
    c1.plotly_chart(tidy(px.area(d, x="day", y="views", color="format", title=f"{unit} views by format",
                                 category_orders={"format": FORMAT_ORDER}, color_discrete_map=FORMAT_COLORS),
                         height=360), width="stretch")
    c2.plotly_chart(tidy(px.bar(d, x="day", y="subscribers_gained", color="format",
                                title=f"{unit} subscribers gained by format",
                                category_orders={"format": FORMAT_ORDER}, color_discrete_map=FORMAT_COLORS),
                         height=360), width="stretch")


TREND_DAYS = 7
TREND_MIN_VIEWS = 50  # videos below this in the last 7 days can't trend (too noisy)


@st.cache_data(ttl=600)
def trending_scores(cids: tuple) -> tuple[pd.DataFrame, date | None]:
    """Two trending scores per video over the last 7 days of per-video data.
    A: 50% views + 30% watch hours + 20% subs gained.
    B: 40% views + 25% watch hours + 15% subs gained + 20% growth vs the 7 days before.
    Each part is the video's percentile rank among the videos compared (0-100), so big and small
    numbers mix fairly."""
    from tracker import report as rpt
    last = q("SELECT MAX(day) AS d FROM video_daily").d[0]
    if not last or not cids:
        return pd.DataFrame(), None
    last = date.fromisoformat(last)
    lo = last - timedelta(days=2 * TREND_DAYS - 1)
    vd = q(f"""SELECT d.video_id, d.day, d.views, d.minutes_watched, d.subscribers_gained,
                      v.title, v.channel_id, v.published_at, v.content_type, v.duration
               FROM video_daily d JOIN videos v ON v.video_id = d.video_id
               WHERE v.channel_id IN ({','.join('?' * len(cids))}) AND d.day BETWEEN ? AND ?""",
           tuple(cids) + (lo.isoformat(), last.isoformat()))
    if vd.empty:
        return pd.DataFrame(), last
    cur = vd.day > (last - timedelta(days=TREND_DAYS)).isoformat()
    g = vd[cur].groupby("video_id").agg(
        title=("title", "first"), channel_id=("channel_id", "first"), published=("published_at", "first"),
        content_type=("content_type", "first"), duration=("duration", "first"),
        views=("views", "sum"), minutes=("minutes_watched", "sum"), subs=("subscribers_gained", "sum"))
    g["views_prev"] = vd[~cur].groupby("video_id").views.sum().reindex(g.index).fillna(0)
    g = g[g.views >= TREND_MIN_VIEWS].copy()
    g["format"] = [rpt.video_kind(c, d) for c, d in zip(g.content_type, g.duration)]
    g["growth"] = (g.views - g.views_prev) / (g.views_prev + 100)  # +100 calms tiny starting numbers
    g["growth_pct"] = [(v - p) / p * 100 if p else float("nan") for v, p in zip(g.views, g.views_prev)]
    return g.reset_index(), last


def _score(g: pd.DataFrame) -> pd.DataFrame:
    g = g.copy()
    r = {c: g[c].rank(pct=True) * 100 for c in ("views", "minutes", "subs", "growth")}
    g["score_a"] = .5 * r["views"] + .3 * r["minutes"] + .2 * r["subs"]
    g["score_b"] = .4 * r["views"] + .25 * r["minutes"] + .15 * r["subs"] + .2 * r["growth"]
    return g


def trending_section(cids: list[str], key: str, many_channels: bool):
    st.subheader("Trending videos")
    g, last = trending_scores(tuple(cids))
    if g.empty:
        st.info("No per-video numbers for the last 7 days yet.")
        return
    first = last - timedelta(days=TREND_DAYS - 1)
    st.caption(f"Last 7 days of per-video data ({first:%d %b} to {last:%d %b}), whatever period is picked. "
               f"**Trending** = 50% views + 30% watch hours + 20% subs gained. **Rising fast** = videos not "
               f"already in Trending, ranked by the same mix (40/25/15) + 20% growth vs the 7 days before, so "
               f"videos taking off show up. Each part is ranked against the other videos here; videos under "
               f"{TREND_MIN_VIEWS} views are left out.")
    fmts = [f for f in ("Video", "Short", "Live") if f in set(g.format)]
    pick = st.pills("Format", fmts, selection_mode="multi", default=fmts, key=f"trend_fmt_{key}")
    g = g[g.format.isin(pick or fmts)]
    if g.empty:
        st.info("Nothing for this choice.")
        return
    g = _score(g)  # ranks are within the chosen formats

    from tracker import teachers as T
    who = T.teachers_of(list(zip(g.video_id, g.title)))

    def growth_text(p):
        return "New" if pd.isna(p) else f"{p:+,.0f}%"

    def table(t, col, growth_first=False):
        out = pd.DataFrame({"#": range(1, len(t) + 1),
                            "Video": [video_link(i, ti) for i, ti in zip(t.video_id, t.title)],
                            "Teacher": [", ".join(who.get(v, [T.UNKNOWN])) for v in t.video_id]})
        if many_channels:
            out["Channel"] = t.channel_id.map(title_by_id).values
        if growth_first:
            out["Growth"] = [growth_text(p) for p in t.growth_pct]
        out["Views"] = t.views.values
        out["Watch hrs"] = (t.minutes / 60).values
        out["Subs"] = t.subs.values
        if not growth_first:
            out["Growth"] = [growth_text(p) for p in t.growth_pct]
        out["Score"] = t[col].values
        return out

    trend = g.sort_values("score_a", ascending=False).head(10)
    rising = g[~g.video_id.isin(trend.video_id)].sort_values("score_b", ascending=False).head(10)
    cfg = {"Views": st.column_config.NumberColumn(format="localized"),
           "Watch hrs": st.column_config.NumberColumn(format="%.0f"),
           "Growth": st.column_config.TextColumn(help="Views vs the 7 days before; New = no views then"),
           "Score": st.column_config.NumberColumn(format="%.0f", help="0-100"),
           "Video": link_col()}
    st.markdown("**🔥 Trending**: biggest on views, watch hours and subs")
    st.dataframe(table(trend, "score_a"), hide_index=True, width="stretch", column_config=cfg)
    st.markdown("**📈 Rising fast**: not in Trending yet, but growing quickly")
    if rising.empty:
        st.caption("No other videos this week.")
    else:
        st.dataframe(table(rising, "score_b", growth_first=True), hide_index=True, width="stretch",
                     column_config=cfg)


def videos_tab(cid):
    trending_section([cid], f"ch_{cid}", many_channels=False)
    st.divider()
    vw = window_rows(cid, "videos")
    if not vw.empty:
        meta = q("SELECT video_id, title, substr(published_at, 1, 10) AS published, duration "
                 "FROM videos WHERE channel_id=?", (cid,))
        vw = vw.merge(meta, on="video_id", how="left")
    if vw.empty:
        st.info("No video rankings yet. They are filled by the next `collect` run.")
    else:
        vw["format"] = vw.content_type.map(fmt_label)
        vw["title"] = vw.title.fillna(vw.video_id)
        vw["length_s"] = vw.duration.map(iso_seconds)
        vw["length"] = vw.length_s.map(dur)
        vw["subs_per_1k"] = vw.subscribers_gained / vw.views.where(vw.views > 0) * 1000
        imp = q("SELECT video_id, SUM(impressions) AS impressions, SUM(ctr * impressions) / 100 AS clicks "
                "FROM video_daily WHERE day BETWEEN ? AND ? AND impressions IS NOT NULL GROUP BY video_id",
                (start.isoformat(), end.isoformat()))
        vw = vw.merge(imp, on="video_id", how="left")
        vw["ctr"] = vw.clicks / vw.impressions.where(vw.impressions > 0) * 100

        formats = [f for f in FORMAT_ORDER if f in set(vw.format)]
        c1, c2 = st.columns([2, 1])
        fmt = c1.radio("Format", formats, horizontal=True,
                       help="Rankings are per format: a 3-hour live and a 40-second Short can't be compared fairly.")
        f = vw[vw.format == fmt]
        if fmt != "Shorts":
            names = [b[0] for b in LENGTH_BUCKETS]
            length = c1.radio("Length", names, horizontal=True,
                              help="Long lessons naturally have a lower % viewed. Compare videos of similar length.")
            _, lo, hi = LENGTH_BUCKETS[names.index(length)]
            if length != "Any length":
                f = f[(f.length_s >= lo) & (f.length_s < hi)]
        default_min = int(max(10, f.views.median())) if not f.empty else 10
        min_views = c2.number_input("Only videos with at least this many views", min_value=0,
                                    value=default_min, step=10,
                                    help="Filters out videos with too few views for a fair comparison. "
                                         "Default: the median views of this format.")
        f = f[f.views >= min_views]
        st.caption(f"{len(f)} {fmt.lower()} with ≥ {min_views:,} views from {start:%d %b} to {end:%d %b %Y} "
                   "(top 200 by views per format).")

        cols = {"title": "Video", "length": "Length", "views": "Views", "avg_view_percentage": "Avg % viewed",
                "avg_view_duration_s": "Avg view duration", "subs_per_1k": "Subs per 1,000 views",
                "subscribers_gained": "Subs gained"}
        cfg = {"Views": st.column_config.NumberColumn(format="localized"),
               "Avg % viewed": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100),
               "Subs per 1,000 views": st.column_config.NumberColumn(format="%.1f"),
               "Watch hours": st.column_config.NumberColumn(format="localized"),
               "Impressions": st.column_config.NumberColumn(format="localized"),
               "CTR %": st.column_config.NumberColumn(format="%.2f%%")}

        vsc = f"vid|{cid}|{start}|{end}"

        def show(df, sort_col, ascending, title, where):
            d = df.sort_values(sort_col, ascending=ascending).head(10)[list(cols)].rename(columns=cols)
            d["Avg view duration"] = d["Avg view duration"].map(dur)
            where.markdown(f"**{title}**")
            show_table(where, vsc, f"{fmt}:{title}", d, "Video", hide_index=True, width="stretch", column_config=cfg,
                       links=dict(zip(f.title, f.video_id)))

        if not f.empty:
            a, b = st.columns(2)
            show(f, "avg_view_percentage", False, "🟢 Best retention (avg % viewed)", a)
            show(f, "avg_view_percentage", True, "🔴 Weakest retention", b)
            a, b = st.columns(2)
            show(f.dropna(subset=["subs_per_1k"]), "subs_per_1k", False, "🟢 Best at gaining subscribers", a)
            show(f.dropna(subset=["subs_per_1k"]), "subs_per_1k", True, "🔴 Weakest at gaining subscribers", b)

            fig = px.scatter(f, x="views", y="avg_view_percentage", size=f.subscribers_gained.clip(lower=0) + 1,
                             color="subs_per_1k", hover_name="title", log_x=True,
                             labels={"views": "Views (log scale)", "avg_view_percentage": "Avg % viewed",
                                     "subs_per_1k": "Subs / 1k views"},
                             title=f"{fmt}: views vs retention (bubble size = subscribers gained)")
            st.plotly_chart(fig, width="stretch")

            with st.expander(f"All {len(f)} {fmt.lower()} in this period"):
                full = f.assign(watch_hours=f.minutes_watched / 60, dur=f.avg_view_duration_s.map(dur))[
                    ["title", "published", "length", "views", "watch_hours", "avg_view_percentage", "dur",
                     "subscribers_gained", "subs_per_1k", "likes", "comments", "shares", "impressions", "ctr"]
                ].rename(columns={"title": "Video", "published": "Published", "length": "Length", "views": "Views",
                                  "watch_hours": "Watch hours", "avg_view_percentage": "Avg % viewed",
                                  "dur": "Avg view duration", "subscribers_gained": "Subs gained",
                                  "subs_per_1k": "Subs per 1,000 views", "likes": "Likes",
                                  "comments": "Comments", "shares": "Shares",
                                  "impressions": "Impressions", "ctr": "CTR %"})
                if full["Impressions"].isna().all():
                    full = full.drop(columns=["Impressions", "CTR %"])
                show_table(st, vsc, f"{fmt}:all", full.sort_values("Views", ascending=False), "Video",
                           hide_index=True, width="stretch", column_config=cfg, links=dict(zip(f.title, f.video_id)))
        if custom:
            if st.session_state.get("edit_mode"):
                st.caption("✏️ Custom periods come live from YouTube and can't be edited; pick a preset period.")
        elif st.session_state.get("edit_mode"):
            raw = vw.sort_values("views", ascending=False)
            edit_box(f"video totals for the {period.lower()}", "video_window", raw,
                     ["channel_id", "window_days", "video_id"],
                     ["views", "minutes_watched", "avg_view_duration_s", "avg_view_percentage",
                      "subscribers_gained", "likes", "comments", "shares"],
                     show={"Video": raw.title, "Format": raw.format}, key=cid)

    # ---- Single-video detail
    st.divider()
    st.subheader("Video detail")
    uploads = q("""
        WITH latest AS (
            SELECT s.* FROM video_snapshots s
            JOIN (SELECT video_id, MAX(captured_at) m FROM video_snapshots GROUP BY video_id) x
              ON s.video_id = x.video_id AND s.captured_at = x.m)
        SELECT v.video_id, v.title, substr(v.published_at, 1, 10) AS published, v.content_type,
               l.views, l.likes, l.comments
        FROM videos v JOIN latest l ON l.video_id = v.video_id
        WHERE v.channel_id = ? ORDER BY v.published_at DESC""", (cid,))
    if uploads.empty:
        st.caption("No uploads.")
        return
    vid = st.selectbox("Video (newest first)", uploads.video_id,
                       format_func=dict(zip(uploads.video_id, uploads.title)).get)
    st.markdown(f"[Open on YouTube](https://www.youtube.com/watch?v={vid})")
    vd = q("SELECT * FROM video_daily WHERE video_id=? ORDER BY day", (vid,))
    if vd.empty:
        st.caption("Daily numbers are pulled only for videos published in the last 60 days.")
    else:
        d1, d2 = st.columns(2)
        d1.plotly_chart(px.bar(vd, x="day", y="views", title="Daily views"), width="stretch")
        d2.plotly_chart(px.line(vd, x="day", y="avg_view_percentage", title="Avg % viewed"), width="stretch")
        if vd.impressions.notna().any():
            d1.plotly_chart(px.line(vd, x="day", y="impressions", title="Daily impressions"), width="stretch")
            d2.plotly_chart(px.line(vd, x="day", y="ctr", title="Daily CTR (%)"), width="stretch")
        edit_box("this video's daily numbers", "video_daily", vd.sort_values("day", ascending=False),
                 ["video_id", "day"], ["views", "minutes_watched", "avg_view_duration_s", "avg_view_percentage",
                                       "likes", "subscribers_gained", "impressions", "ctr"], key=vid)

    with st.expander(f"All {len(uploads)} uploads (public totals)"):
        up = uploads.assign(format=uploads.content_type.map(fmt_label))[
            ["title", "published", "format", "views", "likes", "comments"]]
        show_table(st, f"up|{cid}", "uploads", up, "title", hide_index=True, width="stretch",
                   links=dict(zip(uploads.title, uploads.video_id)))
    if st.session_state.get("edit_mode"):
        snaps = q("""SELECT s.* FROM video_snapshots s JOIN videos v ON v.video_id = s.video_id
                     JOIN (SELECT video_id, MAX(captured_at) m FROM video_snapshots GROUP BY video_id) x
                       ON x.video_id = s.video_id AND x.m = s.captured_at
                     WHERE v.channel_id = ? ORDER BY v.published_at DESC""", (cid,))
        edit_box("upload public totals (latest snapshot; the next daily run takes a new one)", "video_snapshots",
                 snaps, ["video_id", "captured_at"], ["views", "likes", "comments"],
                 show={"Video": snaps.video_id.map(dict(zip(uploads.video_id, uploads.title)))}, key=cid)


def search_audience_tab(cid):
    c1, c2 = st.columns(2)

    search = window_rows(cid, "search")
    if not search.empty:
        search = search.rename(columns={"key": "term"})
    with c1:
        st.subheader("Top YouTube searches")
        if search.empty:
            st.info("No search data yet.")
        else:
            st.plotly_chart(px.bar(search.head(20), x="views", y="term", orientation="h",
                                   title="Views from YouTube search, by search term")
                            .update_yaxes(categoryorder="total ascending", title=None)
                            .update_layout(height=550), width="stretch")
            st.caption("What people typed into YouTube search before watching. Good source of topic ideas.")

    city = window_rows(cid, "city")
    if not city.empty:
        city = city.rename(columns={"key": "city", "extra": "country"})
    with c2:
        st.subheader("Top cities")
        if city.empty:
            st.info("No city data yet.")
        else:
            city["place"] = city.city + " (" + city.country.fillna("") + ")"
            st.plotly_chart(px.bar(city.head(20), x="views", y="place", orientation="h",
                                   title="Views by city")
                            .update_yaxes(categoryorder="total ascending", title=None)
                            .update_layout(height=550), width="stretch")

    st.subheader("Subscribers vs non-subscribers")
    sub = q("SELECT day, key, views, minutes_watched FROM daily_breakdown "
            "WHERE channel_id=? AND dim='subscribed' AND day BETWEEN ? AND ? ORDER BY day",
            (cid, start.isoformat(), end.isoformat()))
    if sub.empty:
        st.info("No data yet.")
        search_edits(cid, search, city, sub)
        return
    sub["viewer"] = sub.key.map(SUB_LABELS).fillna(sub.key)
    tot = sub.groupby("viewer")[["views", "minutes_watched"]].sum()
    tv = tot.views.sum()
    k = st.columns(len(tot) + 1)
    non = tot.views.get("Non-subscribers", 0)
    sc = f"aud|{cid}|{start}|{end}"
    metric(k[0], sc, "Views from non-subscribers", f"{non / tv * 100:.0f}%" if tv else "–",
           help="High = the channel reaches new people; low = it mostly serves existing subscribers.")
    for i, (name, r) in enumerate(tot.iterrows(), start=1):
        metric(k[i], sc, f"Watch time per view · {name}", dur(r.minutes_watched * 60 / r.views) if r.views else "–")
    s = sub.copy()
    s["day"] = pd.to_datetime(s.day)
    if n_days > 28:
        s = s.groupby(["viewer", pd.Grouper(key="day", freq="W-MON", label="left", closed="left")]) \
             .views.sum().reset_index()
    st.plotly_chart(px.area(s, x="day", y="views", color="viewer",
                            color_discrete_map={"Subscribers": "#2563eb", "Non-subscribers": "#f59e0b"},
                            title=("Weekly" if n_days > 28 else "Daily") + " views: subscribers vs non-subscribers"),
                    width="stretch")
    search_edits(cid, search, city, sub)


def search_edits(cid, search, city, sub):
    if not st.session_state.get("edit_mode"):
        return
    if custom:
        st.caption("✏️ Search terms and cities for a custom period come live from YouTube and can't be edited.")
    else:
        for name, df, label in (("search terms", search, "term"), ("cities", city, "city")):
            if not df.empty:
                raw = df.rename(columns={label: "key"})
                edit_box(name, "window_list", raw, ["channel_id", "window_days", "dim", "key"],
                         ["views", "minutes_watched"], key=f"{cid}_{name}")
    raw = q("SELECT * FROM daily_breakdown WHERE channel_id=? AND dim='subscribed' AND day BETWEEN ? AND ? "
            "ORDER BY day DESC, key", (cid, start.isoformat(), end.isoformat()))
    edit_box("subscriber / non-subscriber views per day", "daily_breakdown", raw,
             ["channel_id", "day", "dim", "key"], ["views", "minutes_watched"],
             show={"Viewer": raw.key.map(SUB_LABELS).fillna(raw.key)}, key=f"{cid}_sub")


def single_channel_view(cid):
    st.title(title_by_id[cid])
    st.caption(f"{start:%d %b %Y} to {end:%d %b %Y}" + ("" if custom else f" · {period}"))
    t1, t2, t3, t4 = st.tabs(["Overview", "Formats", "Videos", "Search & audience"])
    with t1:
        overview_tab(cid)
    with t2:
        formats_tab(cid)
    with t3:
        videos_tab(cid)
    with t4:
        search_audience_tab(cid)


# ============================================================================
# View 3: daily report
# ============================================================================
def daily_report_view():
    from tracker import report as rpt

    st.title("Daily report")
    ready = rpt.data_available_until(rpt.all_report_ids())
    if ready is None:
        st.info("No data yet.")
        return
    c1, c2 = st.columns([1, 2])
    day = c1.date_input("Report date", value=ready, max_value=date.today(), format="DD/MM/YYYY")
    c2.caption(f"YouTube has full data up to **{ready:%d %b %Y}**. "
               "It publishes each day's numbers 2-3 days later, so the newest days appear after the next daily run.")
    if day > ready:
        st.warning(f"YouTube hasn't published the numbers for {day:%d %b} yet (available up to {ready:%d %b}). "
                   "Views, watch hours and subscribers will show 0 until then.")

    rep = rpt.build_report(day)
    groups = list(rep["groups"])

    # ---- Inputs typed by the team
    with st.form(f"manual_{day}"):
        st.markdown("**Team inputs** (not available from YouTube)")
        cols = st.columns(len(groups))
        leads = {}
        for col, g in zip(cols, groups):
            cur = rep["groups"][g]["leads"]
            leads[g] = col.number_input(f"Leads · {g}", min_value=0, step=1,
                                        value=cur if cur is not None else None, placeholder="—")
        ach = st.text_area("Achievement of the Day", value=rep["achievement"], height=90)
        if st.form_submit_button("Save"):
            rpt.save_manual(day, {**{(g, "leads"): v for g, v in leads.items()}, ("_all", "achievement"): ach})
            st.success("Saved.")
            st.rerun()

    # ---- The report itself
    st.html(rpt.to_html(rep, standalone=False, tx=ui_text.tx))

    if st.session_state.get("edit_mode"):
        with st.expander("✏️ Edit numbers: report cells", expanded=True):
            st.caption("Type over any cell; the report, download and text copy use it. Clear a cell to go back to "
                       "the calculated value. To fix the underlying data instead (so charts change too), "
                       "use the edit boxes in the channel views.")
            grid = pd.DataFrame({g: [rpt.cell(rep, g, r) for r in rpt.ROWS] for g in groups}, index=rpt.ROWS)
            with st.form(f"cells_{day}"):
                out = st.data_editor(grid, width="stretch", num_rows="fixed")
                if st.form_submit_button("Save changes", type="primary"):
                    changes = {}
                    for g in groups:
                        for r in rpt.ROWS:
                            new = (out.at[r, g] or "").strip()
                            if new == grid.at[r, g]:
                                continue
                            calc = rpt.computed_cell(rep["groups"][g], r)
                            changes[(g, r)] = "" if new in ("", calc) else new
                    if changes:
                        rpt.save_cell_overrides(day, changes)
                        st.session_state.flash = f"Saved {len(changes)} cell{'s' if len(changes) > 1 else ''}."
                    st.rerun()
            if rep["overrides"]:
                st.caption("Typed over: " + ", ".join(f"{g} · {r}" for g, r in rep["overrides"]))

    d1, d2 = st.columns(2)
    d1.download_button("⬇ Download report (open → Print → Save as PDF)", rpt.to_html(rep, tx=ui_text.tx),
                       file_name=f"{day:%d %b} YT Report.html", mime="text/html")
    with d2.popover("Copy as text (WhatsApp / email)"):
        st.code(rpt.to_text(rep, tx=ui_text.tx), language=None)

    # ---- How each column moved vs the day before, with its last 14 days
    gmap = {c["id"]: g for g, chans in rpt.load_groups().items() for c in chans}
    ids = tuple(gmap)
    first = day - timedelta(days=13)
    hist = q(f"SELECT channel_id, day, views, minutes_watched, subscribers_gained, subscribers_lost "
             f"FROM channel_daily WHERE channel_id IN ({','.join('?' * len(ids))}) AND day BETWEEN ? AND ?",
             ids + (first.isoformat(), day.isoformat()))
    if not hist.empty:
        hist["group"] = hist.channel_id.map(gmap)
        hist["gained"] = hist.subscribers_gained
        hist["hours"] = hist.minutes_watched / 60
        days = pd.date_range(first, day).strftime("%Y-%m-%d")
        st.subheader(f"{day:%d %b} vs {day - timedelta(days=1):%d %b}")
        st.caption("Each card: the day's number, the change from the day before, and the last 14 days.")
        cols = st.columns(len(groups))
        for col, g in zip(cols, groups):
            hg = hist[hist.group == g].groupby("day")[["views", "hours", "gained"]].sum().reindex(days, fill_value=0)
            today, yday = hg.iloc[-1], hg.iloc[-2]
            col.markdown(f"**{g}**")
            sc = f"rep|{day}|{g}"
            metric(col, sc, "Views", f"{int(today.views):,}", delta_str(today.views, yday.views), border=True,
                   chart_data=hg.views.tolist(), chart_type="area")
            metric(col, sc, "Watch hours", f"{today.hours:,.1f}", delta_str(today.hours, yday.hours), border=True,
                   chart_data=hg.hours.round(1).tolist(), chart_type="area")
            metric(col, sc, "Subscribers gained", f"{int(today.gained):,}", f"{int(today.gained - yday.gained):+,}",
                   border=True, chart_data=hg.gained.tolist(), chart_type="bar")

        trend = hist.groupby(["day", "group"]).views.sum().reset_index()
        fig = px.line(trend, x="day", y="views", color="group", markers=True, color_discrete_map=GROUP_COLORS,
                      title="Views per column, last 14 days")
        fig.add_vline(x=day.isoformat(), line_dash="dot", line_color=FLAT)
        st.plotly_chart(tidy(fig, height=340), width="stretch")

    # ---- Supporting detail
    if rep["top_videos"]:
        with st.expander("Top videos of the day (ideas for 'Achievement of the Day')", expanded=True):
            tv = pd.DataFrame(rep["top_videos"])
            tv["watch_hours"] = tv.minutes_watched / 60
            show_table(st, f"rep|{day}", "top videos",
                       tv[["group", "channel", "title", "views", "watch_hours", "subscribers_gained"]]
                       .rename(columns={"group": "Group", "channel": "Channel", "title": "Video", "views": "Views",
                                        "watch_hours": "Watch hours", "subscribers_gained": "Subs gained"}),
                       "Video", hide_index=True, width="stretch",
                       column_config={"Watch hours": st.column_config.NumberColumn(format="%.1f")})
            st.caption("Only videos published in the last 60 days have daily numbers.")
    with st.expander(f"Uploads on {day:%d %b} ({len(rep['uploads'])})"):
        if rep["uploads"]:
            up = pd.DataFrame(rep["uploads"])
            up["length"] = up.length.map(dur)
            st.dataframe(up[["group", "channel", "published", "kind", "length", "title"]]
                         .rename(columns={"group": "Group", "channel": "Channel", "published": "Time (IST)",
                                          "kind": "Type", "length": "Length", "title": "Title"}),
                         hide_index=True, width="stretch")
        else:
            st.caption("No uploads found for this day.")
    with st.expander("Which channels are in each column"):
        all_ids = set(rpt.all_report_ids())
        for g in groups:
            st.markdown(f"**{g}:** " + ", ".join(c["name"] for c in rep["groups"][g]["channels"]))
        other = channels[(~channels.channel_id.isin(all_ids)) & (channels.views > 0)]
        if not other.empty:
            st.markdown("**Not in the report:** " + ", ".join(other.title))
        st.caption("To change the grouping, edit `report_groups.json` in the project folder.")


# ============================================================================
# View 4: teachers
# ============================================================================
def teachers_view():
    from tracker import report as rpt
    from tracker import teachers as T
    st.title("Teachers")
    first = q("SELECT MIN(day) AS d FROM video_daily").d[0]
    st.caption(f"{start:%d %b %Y} to {end:%d %b %Y} · Teacher comes from the end of each video title "
               "(e.g. \"… | Sunil Sir\"); spellings are merged by teachers.json. A video with two teachers "
               "counts for both. Δ compares with the period just before.")
    if first and date.fromisoformat(first) > prev_start:
        st.caption(f"Per-video numbers start on {date.fromisoformat(first):%d %b %Y}, so earlier days are missing.")

    ids = tuple(channels.channel_id)
    vd = q(f"""SELECT d.video_id, d.day, d.views, d.minutes_watched, d.subscribers_gained, d.avg_view_percentage,
                      v.title, v.channel_id, v.published_at, v.content_type, v.duration
               FROM video_daily d JOIN videos v ON v.video_id = d.video_id
               WHERE v.channel_id IN ({','.join('?' * len(ids))}) AND d.day BETWEEN ? AND ?""",
           ids + (prev_start.isoformat(), end.isoformat()))
    if vd.empty:
        st.info("No per-video numbers for this period yet.")
        return

    grp = group_of()
    vd["segment"] = vd.channel_id.map(grp).fillna("Not in report")
    u = vd.drop_duplicates("video_id")  # work out each video's format once, not once per day
    vd["format"] = vd.video_id.map(dict(zip(u.video_id, [rpt.video_kind(c, d) for c, d in
                                                         zip(u.content_type.tolist(), u.duration.tolist())])))
    c1, c2 = st.columns(2)
    segs = sorted(vd.segment.unique())
    pick_s = c1.pills("Segment", segs, selection_mode="multi", default=segs, key="tch_seg")
    fmts = [f for f in ("Video", "Short", "Live") if f in set(vd.format)]
    pick_f = c2.pills("Format", fmts, selection_mode="multi", default=fmts, key="tch_fmt")
    vd = vd[vd.segment.isin(pick_s or segs) & vd.format.isin(pick_f or fmts)]
    if vd.empty:
        st.info("Nothing for this choice.")
        return

    vd["day"] = pd.to_datetime(vd.day)
    vd["avp_w"] = vd.avg_view_percentage.fillna(0) * vd.views
    is_cur = vd.day >= pd.Timestamp(start)
    per_vid = vd[is_cur].groupby("video_id").agg(
        title=("title", "first"), channel_id=("channel_id", "first"), segment=("segment", "first"),
        format=("format", "first"), published=("published_at", "first"), views=("views", "sum"),
        minutes=("minutes_watched", "sum"), subs=("subscribers_gained", "sum"), avp_w=("avp_w", "sum"))
    prev_v = vd[~is_cur].groupby("video_id").views.sum()
    who = T.teachers_of(list(zip(per_vid.index, per_vid.title)))
    per_vid["teacher"] = [who[v] for v in per_vid.index]
    per_vid["views_prev"] = prev_v.reindex(per_vid.index).fillna(0)
    pub = pd.to_datetime(per_vid.published, errors="coerce", utc=True).dt.tz_convert("Asia/Kolkata").dt.date
    per_vid["new"] = (pub >= start) & (pub <= end)
    ex = per_vid.reset_index().explode("teacher")
    gone = T.former()
    if gone and not st.toggle("Show former teachers", key="tch_former",
                              help="Teachers no longer with us (listed under 'former' in teachers.json)."):
        ex = ex[~ex.teacher.isin(gone)]
        if ex.empty:
            st.info("Nothing for this choice.")
            return

    tbl = ex.groupby("teacher").agg(
        videos=("video_id", "nunique"), new=("new", "sum"), views=("views", "sum"), views_prev=("views_prev", "sum"),
        minutes=("minutes", "sum"), subs=("subs", "sum"), avp_w=("avp_w", "sum"),
        segment=("segment", lambda s: s.value_counts().index[0]))
    top_rows = ex.sort_values("views", ascending=False).drop_duplicates("teacher").set_index("teacher")
    top = pd.Series([video_link(i, ti) for i, ti in zip(top_rows.video_id, top_rows.title)], index=top_rows.index)
    complete = bool(first) and date.fromisoformat(first) <= prev_start
    table = pd.DataFrame({
        "Teacher": tbl.index,
        "Segment": tbl.segment,
        "Videos watched": tbl.videos,
        "New uploads": tbl.new.astype(int),
        "Views": tbl.views,
        "Views Δ": [pct(a, b, complete) for a, b in zip(tbl.views, tbl.views_prev)],
        "Watch hours": tbl.minutes / 60,
        "Subs gained": tbl.subs,
        "Avg % viewed": (tbl.avp_w / tbl.views.where(tbl.views > 0)),
        "Views per video": tbl.views / tbl.videos,
        "Subs per 1,000 views": tbl.subs / tbl.views.where(tbl.views > 0) * 1000,
        "Top video": top.reindex(tbl.index),
    }).sort_values("Views", ascending=False).reset_index(drop=True)
    named = table[table.Teacher != T.UNKNOWN]

    sc = f"tch|{start}|{end}"
    k1, k2, k3, k4 = st.columns(4)
    total = per_vid.views.sum()
    unk = per_vid[per_vid.teacher.map(lambda t: t == [T.UNKNOWN])].views.sum()
    metric(k1, sc, "Teachers", f"{len(named):,}", border=True)
    metric(k2, sc, "Views with a teacher", f"{(total - unk) / total * 100:.0f}%" if total else "–", border=True,
           help="Share of views from videos whose title names a teacher")
    if not named.empty:
        metric(k3, sc, "Most views", f"{int(named.Views.iloc[0]):,}", named.Teacher.iloc[0],
               delta_color="off", delta_arrow="off", border=True)
        best = named[named.Views >= 1000].sort_values("Subs per 1,000 views", ascending=False)
        if not best.empty:
            metric(k4, sc, "Best subs per 1K views", f"{best['Subs per 1,000 views'].iloc[0]:.1f}",
                   best.Teacher.iloc[0], delta_color="off", delta_arrow="off", border=True,
                   help="Subscribers gained per 1,000 views (teachers with at least 1,000 views)")

    show_unknown = st.toggle("Include videos with no teacher found", value=False, key="tch_unk")
    shown_tbl = table if show_unknown else named
    st.subheader("All teachers")
    shown_tbl = show_table(st, sc, "teachers", shown_tbl, "Teacher",
                           style=lambda d: color_changes(d, ["Views Δ"], []),
                           hide_index=True, width="stretch", height=min(38 * len(shown_tbl) + 40, 620),
                           column_config={
        "Views": st.column_config.NumberColumn(format="localized"),
        "Views Δ": st.column_config.NumberColumn(format="%+.1f%%", help="vs the previous period of the same length"),
        "Watch hours": st.column_config.NumberColumn(format="localized"),
        "Subs gained": st.column_config.NumberColumn(format="localized"),
        "Avg % viewed": st.column_config.NumberColumn(format="%.0f%%"),
        "Views per video": st.column_config.NumberColumn(format="localized"),
        "Subs per 1,000 views": st.column_config.NumberColumn(format="%.1f"),
        "New uploads": st.column_config.NumberColumn(help="Published in this period"),
        "Videos watched": st.column_config.NumberColumn(help="Videos with at least one view in this period"),
        "Top video": link_col("Top video"),
    })

    top15 = shown_tbl.head(15).iloc[::-1]
    if not top15.empty:
        c1, c2 = st.columns(2)
        fig = px.bar(top15, x="Views", y="Teacher", orientation="h", title="Views by teacher (top 15)",
                     text=top15.Views.map(lambda v: f"{v:,.0f}"), color="Segment", color_discrete_map=GROUP_COLORS)
        fig.update_traces(textposition="outside", cliponaxis=False)
        fig.update_yaxes(title=None, categoryorder="array", categoryarray=list(top15.Teacher))
        c1.plotly_chart(tidy(fig, height=480, legend_top=False), width="stretch")
        rate = shown_tbl[shown_tbl.Views >= 1000].sort_values("Subs per 1,000 views").tail(15)
        fig = px.bar(rate, x="Subs per 1,000 views", y="Teacher", orientation="h",
                     title="Subscribers per 1,000 views (teachers with 1,000+ views)",
                     text=rate["Subs per 1,000 views"].map(lambda v: f"{v:.1f}"), color="Segment",
                     color_discrete_map=GROUP_COLORS)
        fig.update_traces(textposition="outside", cliponaxis=False)
        fig.update_yaxes(title=None, categoryorder="array", categoryarray=list(rate.Teacher))
        c2.plotly_chart(tidy(fig, height=480, legend_top=False), width="stretch")

    # ---- One teacher's videos
    st.subheader("A teacher's videos")
    names = list(table.Teacher)
    t = st.selectbox("Teacher", names, key="tch_pick")
    mine = ex[ex.teacher == t].sort_values("views", ascending=False)
    st.dataframe(pd.DataFrame({
        "Video": [video_link(i, ti) for i, ti in zip(mine.video_id, mine.title)],
        "Channel": mine.channel_id.map(title_by_id), "Format": mine.format,
        "Published": pd.to_datetime(mine.published, errors="coerce", utc=True).dt.tz_convert("Asia/Kolkata").dt.date,
        "Views": mine.views, "Watch hours": mine.minutes / 60, "Subs gained": mine.subs,
        "Avg % viewed": mine.avp_w / mine.views.where(mine.views > 0),
    }), hide_index=True, width="stretch", height=min(38 * len(mine) + 40, 520), column_config={
        "Video": link_col(),
        "Views": st.column_config.NumberColumn(format="localized"),
        "Watch hours": st.column_config.NumberColumn(format="%.1f"),
        "Avg % viewed": st.column_config.NumberColumn(format="%.0f%%"),
    })

    # ---- Edit mode: set or correct a video's teacher
    if editing():
        hand = T.manual()
        auto_t, auto_src = T.teachers_of(list(zip(per_vid.index, per_vid.title)), with_source=True)

        def auto(v, ti):
            if auto_src.get(v) in ("Title", "Description"):
                return ", ".join(auto_t[v]) + f"  ({auto_src[v].lower()})"
            return "—"
        with st.expander("✏️ Set teachers by hand"):
            only_unknown = st.toggle("Only videos with no teacher found", value=True, key="tch_only_unk")
            pool = per_vid.sort_values("views", ascending=False)
            found = {v: auto(v, ti) for v, ti in zip(pool.index, pool.title)}
            if only_unknown:
                pool = pool[[found[v] == "—" and v not in hand for v in pool.index]]
            ed = pool.head(300)
            base = pd.DataFrame({
                "video_id": ed.index,
                "Video": [video_link(v, ti) for v, ti in zip(ed.index, ed.title)],
                "Views": ed.views.values,
                "Found automatically": [found[v] for v in ed.index],
                "Teacher (typed)": [hand.get(v, "") for v in ed.index],
            })
            st.caption(f"Type a teacher to override what was found (two teachers: \"A, B\"). Clear the box to go "
                       "back to automatic. Use the exact name from the table above so it groups together. "
                       f"Click a title to open the video. Showing the {len(ed)} most-viewed of {len(pool)} videos.")
            with st.form("tch_edit"):
                out = st.data_editor(base.drop(columns="video_id"), hide_index=True, width="stretch",
                                     disabled=["Video", "Views", "Found automatically"], num_rows="fixed", height=420,
                                     column_config={"Video": link_col(),
                                                    "Views": st.column_config.NumberColumn(format="localized")})
                if st.form_submit_button("Save teachers", type="primary"):
                    changes = {vid: (new or "").strip() or None
                               for vid, old, new in zip(base.video_id, base["Teacher (typed)"], out["Teacher (typed)"])
                               if (old or "").strip() != (new or "").strip()}
                    if changes:
                        T.set_manual(changes)
                        st.session_state.flash = f"Saved {len(changes)} teacher{'s' if len(changes) > 1 else ''}."
                    st.rerun()


# ============================================================================
# View 5: competitors
# ============================================================================
def competitors_view():
    from tracker import competitors as C
    from tracker import report as rpt
    st.title("Competitors")
    try:
        cc = q("SELECT * FROM comp_channels")
    except Exception:
        cc = pd.DataFrame()
    if cc.empty:
        st.info("No competitor data yet. Run `python -m tracker competitors` (the daily run does it too).")
        return
    days = q("SELECT DISTINCT day FROM comp_snapshots ORDER BY day").day.tolist()
    today, first_day = date.fromisoformat(days[-1]), date.fromisoformat(days[0])
    week = [d for d in days if date.fromisoformat(d) <= today - timedelta(days=7)]
    then = week[-1] if week else None  # the snapshot ~7 days back, once we have one
    st.caption(f"Public numbers only: YouTube gives no watch hours for other people's channels. "
               f"Collected daily since {first_day:%d %b %Y}, latest {today:%d %b}. Channels are listed in "
               "competitors.json. Uploads compare the period picked in the sidebar ("
               f"{start:%d %b} to {end:%d %b}); growth uses the last 7 days.")
    if not then:
        st.info(f"Growth numbers (views and subscribers gained in 7 days) appear from "
                f"{first_day + timedelta(days=7):%d %b}, after a week of daily snapshots. Until then, "
                "videos and topics are ranked by the views of recent uploads.")

    segs = [s for s in ["NEET", "Class 12", "Foundation 9 & 10"] if s in set(cc.segment)]
    c1, c2 = st.columns([2, 2])
    with c1:
        seg = st.segmented_control("Segment", segs, default=segs[0], key="comp_seg") or segs[0]
    all_f = ["Video", "Short", "Live"]
    with c2:
        pick_f = st.pills("Format", all_f, selection_mode="multi", default=all_f, key="comp_fmt") or all_f
    cc = cc[cc.segment == seg]
    cids = tuple(cc.channel_id)
    mk = ",".join("?" * len(cids))

    # ---- Channels: theirs and ours side by side
    snap = q(f"SELECT * FROM comp_snapshots WHERE channel_id IN ({mk}) AND day IN (?, ?)",
             cids + (today.isoformat(), then or today.isoformat()))
    now_s = snap[snap.day == today.isoformat()].set_index("channel_id")
    old_s = snap[snap.day == then].set_index("channel_id") if then else pd.DataFrame()
    vids = q(f"""SELECT v.video_id, v.channel_id, v.title, v.published_at, v.duration, v.content_type,
                        s.views, s.likes, s.comments
                 FROM comp_videos v JOIN comp_video_snaps s ON s.video_id = v.video_id AND s.day = ?
                 WHERE v.channel_id IN ({mk})""", (today.isoformat(),) + cids)
    if then:
        old_v = q(f"""SELECT s.video_id, s.views AS views_then FROM comp_video_snaps s JOIN comp_videos v
                      ON v.video_id = s.video_id WHERE s.day = ? AND v.channel_id IN ({mk})""", (then,) + cids)
        vids = vids.merge(old_v, on="video_id", how="left")
    else:
        vids["views_then"] = float("nan")
    vids["pub"] = pd.to_datetime(vids.published_at, utc=True).dt.tz_convert("Asia/Kolkata").dt.date
    vids["format"] = [rpt.video_kind(c, d) for c, d in zip(vids.content_type.tolist(), vids.duration.tolist())]
    recent7 = vids.pub > today - timedelta(days=7)
    vids["gained"] = vids.views - vids.views_then
    vids.loc[vids.gained.isna() & recent7, "gained"] = vids.views  # new this week: all its views are new
    in_period = (vids.pub >= start) & (vids.pub <= end)

    FMT_COUNT = {"Video": "Long videos", "Short": "Shorts", "Live": "Lives"}
    FMT_AVG = {"Video": "Avg views per long video", "Short": "Avg views per Short", "Live": "Avg views per live"}

    def per_format(df):
        out = {}
        for f in pick_f:
            d = df[df.format == f]
            out[FMT_COUNT[f]] = len(d)
            out[FMT_AVG[f]] = d.views.mean() if len(d) else None
        return out

    rows = []
    for r in cc.itertuples():
        n = now_s.loc[r.channel_id] if r.channel_id in now_s.index else None
        o = old_s.loc[r.channel_id] if then and r.channel_id in old_s.index else None
        mine = vids[(vids.channel_id == r.channel_id) & in_period]
        rows.append({"Channel": r.title,
                     "Subscribers": n.subscribers if n is not None else None,
                     "Subs gained (7d)": (n.subscribers - o.subscribers) if o is not None else None,
                     "Views gained (7d)": (n.views - o.views) if o is not None else None,
                     **per_format(mine)})
    tbl = pd.DataFrame(rows).sort_values("Subscribers", ascending=False)
    sc = f"cmp|{seg}|{start}|{end}"
    num = st.column_config.NumberColumn
    cfg = {
        "Subscribers": num(format="localized"),
        "Subs gained (7d)": num(format="localized"),
        "Views gained (7d)": num(format="localized"),
        **{c: num(format="localized", help="Views so far of the period's uploads") for c in FMT_AVG.values()},
        **{c: num(help="Public uploads in the period picked in the sidebar") for c in FMT_COUNT.values()},
    }
    st.subheader("Competitor channels")
    show_table(st, sc, "channels", tbl, "Channel", hide_index=True, width="stretch", column_config=cfg)
    st.caption("YouTube rounds other channels' subscriber counts (e.g. 843K), so small subscriber changes "
               "may show as 0. Competitors' numbers cover their uploads from the last 90 days. Shorts are "
               "videos up to 3 minutes; Lives are past live streams.")

    # ---- Ours: each of our channels in this segment, same columns, plus a total
    grp = group_of()
    ours = [c for c in channels.channel_id if grp.get(c) == seg]
    if ours:
        om = ",".join("?" * len(ours))
        osn = latest_snapshots(tuple(ours)).set_index("channel_id")
        ov = q(f"""SELECT v.channel_id, v.published_at, v.content_type, v.duration, s.views FROM videos v JOIN video_snapshots s ON s.video_id = v.video_id
                   AND s.captured_at = (SELECT MAX(captured_at) FROM video_snapshots WHERE video_id = v.video_id)
                   WHERE v.channel_id IN ({om}) AND COALESCE(v.privacy,'public')='public'""", tuple(ours))
        ov["pub"] = pd.to_datetime(ov.published_at, utc=True).dt.tz_convert("Asia/Kolkata").dt.date
        ov = ov[(ov.pub >= start) & (ov.pub <= end)]
        ov["format"] = [rpt.video_kind(c, d) for c, d in zip(ov.content_type.tolist(), ov.duration.tolist())]
        cd = q(f"""SELECT channel_id, SUM(views) v, SUM(subscribers_gained) - SUM(COALESCE(subscribers_lost, 0)) s
                   FROM channel_daily WHERE channel_id IN ({om}) AND day > ? GROUP BY channel_id""",
               tuple(ours) + ((date.fromisoformat(last_day) - timedelta(days=7)).isoformat(),)
               ).set_index("channel_id") if last_day else pd.DataFrame()
        names = dict(zip(channels.channel_id, channels.title))
        our_rows = []
        for c in ours:
            our_rows.append({"Channel": names.get(c, c),
                             "Subscribers": osn.subscribers.get(c) if not osn.empty else None,
                             "Subs gained (7d)": cd.s.get(c) if not cd.empty else None,
                             "Views gained (7d)": cd.v.get(c) if not cd.empty else None,
                             **per_format(ov[ov.channel_id == c])})
        ot = pd.DataFrame(our_rows).sort_values("Subscribers", ascending=False)
        total = {"Channel": f"Total ({len(ours)} channels)"}
        for col in ot.columns[1:]:
            total[col] = ot[col].sum(min_count=1) if not col.startswith("Avg") else None
        total.update({k: v for k, v in per_format(ov).items() if k in FMT_AVG.values()})  # true average over all uploads
        ot = pd.concat([ot, pd.DataFrame([total])], ignore_index=True)
        st.subheader(f"Our channels · {seg}")
        show_table(st, sc, "ours", ot, "Channel", hide_index=True, width="stretch", column_config={
            **cfg, "Subs gained (7d)": num(format="localized", help="New minus lost, last 7 days of YouTube Analytics"),
            "Views gained (7d)": num(format="localized", help="Last 7 days of YouTube Analytics")})
        st.caption("Same columns as the competitor table. The total row adds up our channels; its averages are "
                   "over all their uploads together.")

    # ---- Their fastest-growing videos
    st.subheader("Their fastest-growing videos")
    fast = vids[vids.format.isin(pick_f)].dropna(subset=["gained"]).sort_values("gained", ascending=False).head(20)
    st.dataframe(pd.DataFrame({
        "Video": [video_link(i, ti) for i, ti in zip(fast.video_id, fast.title)],
        "Channel": fast.channel_id.map(dict(zip(cc.channel_id, cc.title))), "Format": fast.format,
        "Published": fast.pub, "Views gained (7d)": fast.gained, "Total views": fast.views,
        "Likes": fast.likes, "Comments": fast.comments,
    }), hide_index=True, width="stretch", column_config={
        "Video": link_col(),
        "Views gained (7d)": st.column_config.NumberColumn(format="localized"),
        "Total views": st.column_config.NumberColumn(format="localized"),
        "Likes": st.column_config.NumberColumn(format="localized"),
    })

    # ---- Trending topics: theirs vs ours
    st.subheader("Trending topics")
    st.caption("Words and two-word phrases in the titles of their videos, weighted by views gained in the "
               "last 7 days" + ("" if then else " (for now: views of uploads from the last 7 days)") +
               ". A topic must appear in 3+ videos from 2+ competitor channels, so one channel's batch "
               "names drop out. 'Our videos' counts our uploads in the last 30 days whose title has it.")
    tv = vids[vids.format.isin(pick_f)].dropna(subset=["gained"])
    tp = C.topics(list(zip(tv.title, tv.gained, tv.channel_id)))[:25]
    if not tp:
        st.info("Not enough recent competitor videos to find topics yet.")
        return
    our_t = q(f"""SELECT v.title, s.views, v.content_type, v.duration FROM videos v JOIN video_snapshots s ON s.video_id = v.video_id
                  AND s.captured_at = (SELECT MAX(captured_at) FROM video_snapshots WHERE video_id = v.video_id)
                  WHERE v.channel_id IN ({','.join('?' * len(ours))}) AND v.published_at >= ?""",
              tuple(ours) + ((today - timedelta(days=30)).isoformat(),)) if ours else pd.DataFrame(
        columns=["title", "views", "content_type", "duration"])
    our_t = our_t[[rpt.video_kind(c, d) in pick_f for c, d in zip(our_t.content_type.tolist(), our_t.duration.tolist())]]
    our_p = [(C.phrases(t), v or 0) for t, v in zip(our_t.title, our_t.views)]
    topic_tbl = pd.DataFrame([{
        "Topic": p, "Their videos": n, "Channels": ch, "Their views gained": g,
        "Our videos": sum(1 for ph, _ in our_p if p in ph),
        "Our views on them": sum(v for ph, v in our_p if p in ph),
    } for p, n, ch, g in tp])
    st.dataframe(topic_tbl, hide_index=True, width="stretch", column_config={
        "Their views gained": st.column_config.NumberColumn(format="localized"),
        "Our views on them": st.column_config.NumberColumn(format="localized"),
        "Our videos": st.column_config.NumberColumn(help="0 = a topic they cover and we haven't recently"),
    })


# ============================================================================
# Video page (opened from any linked video title: ?video=<id>)
# ============================================================================
def video_page(vid: str):
    from tracker import report as rpt
    from tracker import teachers as T
    ours = q("SELECT v.*, c.title AS channel FROM videos v JOIN channels c ON c.channel_id = v.channel_id "
             "WHERE v.video_id = ?", (vid,))
    theirs = pd.DataFrame()
    if ours.empty:
        try:
            theirs = q("SELECT v.*, c.title AS channel FROM comp_videos v JOIN comp_channels c "
                       "ON c.channel_id = v.channel_id WHERE v.video_id = ?", (vid,))
        except Exception:
            pass
    row = ours if not ours.empty else theirs
    if row.empty:
        st.title("Video not found")
        st.link_button("← Dashboard", "/")
        return
    r = row.iloc[0]
    fmt = rpt.video_kind(r.get("content_type"), r.duration)
    url = f"https://www.youtube.com/{'shorts/' + vid if fmt == 'Short' else 'watch?v=' + vid}"
    pub = pd.Timestamp(r.published_at).tz_convert("Asia/Kolkata")
    secs = rpt.iso_seconds(r.duration)

    st.title(r.title)
    bits = [f"**{r.channel}**" + ("" if not theirs.empty else ""), f"published {pub:%d %b %Y, %H:%M}", fmt]
    if secs:
        bits.append(dur(secs))
    if ours.empty:
        bits.append("competitor")
    else:
        bits.append("teacher: " + ", ".join(T.teachers_of([(vid, r.title)])[vid]))
    st.markdown(" · ".join(bits))
    b1, b2, _ = st.columns([1, 1, 4])
    b1.link_button("▶ Open on YouTube", url, type="primary", width="stretch")
    b2.link_button("← Dashboard", "/", width="stretch")

    left, right = st.columns([2, 3])
    with left:
        st.video(f"https://www.youtube.com/watch?v={vid}")
    sc = f"video|{vid}"
    with right:
        if not ours.empty:
            snap = q("SELECT * FROM video_snapshots WHERE video_id=? ORDER BY captured_at DESC LIMIT 1", (vid,))
            vd = q("SELECT * FROM video_daily WHERE video_id=? ORDER BY day", (vid,))
            k1, k2, k3 = st.columns(3)
            if not snap.empty:
                s0 = snap.iloc[0]
                metric(k1, sc, "Total views", f"{int(s0.views or 0):,}", border=True)
                metric(k2, sc, "Likes", f"{int(s0.likes or 0):,}", border=True)
                metric(k3, sc, "Comments", f"{int(s0.comments or 0):,}", border=True)
            if not vd.empty:
                k4, k5, k6 = st.columns(3)
                v = vd.views.sum()
                metric(k4, sc, "Watch hours", f"{vd.minutes_watched.sum() / 60:,.1f}", border=True)
                metric(k5, sc, "Subs gained", f"{int(vd.subscribers_gained.sum()):,}", border=True)
                metric(k6, sc, "Avg % viewed",
                       f"{(vd.avg_view_percentage.fillna(0) * vd.views).sum() / v:.0f}%" if v else "–", border=True)
                st.caption(f"Watch hours, subs and % viewed: per-day YouTube Analytics from {vd.day.min()} "
                           f"to {vd.day.max()}.")
        else:
            sn = q("SELECT * FROM comp_video_snaps WHERE video_id=? ORDER BY day", (vid,))
            k1, k2, k3 = st.columns(3)
            if not sn.empty:
                s0 = sn.iloc[-1]
                metric(k1, sc, "Total views", f"{int(s0.views or 0):,}", border=True)
                metric(k2, sc, "Likes", f"{int(s0.likes or 0):,}", border=True)
                metric(k3, sc, "Comments", f"{int(s0.comments or 0):,}", border=True)
            st.caption("Competitor video: public numbers only, one snapshot a day.")

    if not ours.empty and not vd.empty:
        d1, d2 = st.columns(2)
        fig = px.bar(vd, x="day", y="views", title="Views per day")
        d1.plotly_chart(tidy(fig, height=320), width="stretch")
        fig = px.line(vd.assign(hours=vd.minutes_watched / 60), x="day", y="hours", title="Watch hours per day",
                      markers=True)
        d2.plotly_chart(tidy(fig, height=320), width="stretch")
        with st.expander("Day by day"):
            st.dataframe(vd.sort_values("day", ascending=False).drop(columns=["video_id"]).rename(columns=COL_LABELS),
                         hide_index=True, width="stretch")
    elif ours.empty and len(sn) > 1:
        sn = sn.assign(gained=sn.views.diff())
        fig = px.bar(sn.dropna(subset=["gained"]), x="day", y="gained", title="Views gained per day")
        st.plotly_chart(tidy(fig, height=320), width="stretch")


def rename_panel(slot):
    """Edit mode: every text shown on this screen, with a box to rename it."""
    texts = ui_text.seen()
    renamed = st.session_state.get("_tx", {})
    with ui_text.off(), slot.expander(f"🔤 Rename text on this screen ({len(renamed)} renamed)"):
        find = st.text_input("Find", placeholder="e.g. report column", key="tx_find")
        rows = [t for t in texts if find.lower() in t.lower()] if find else texts
        # Renamed texts not on this screen stay listed under the filter too, so they can be undone
        rows += [t for t in renamed if t not in rows and (not find or find.lower() in t.lower())]
        if not rows:
            st.caption("Nothing matches.")
            return
        grid = pd.DataFrame({"Original": rows, "Shown as": [renamed.get(t, t) for t in rows]})
        with st.form("rename_form"):
            out = st.data_editor(grid, hide_index=True, disabled=["Original"], num_rows="fixed",
                                 height=min(38 * len(grid) + 40, 460), key=f"tx_grid_{find}")
            if st.form_submit_button("Save names", type="primary"):
                ui_text.save({o: (s or "").strip() for o, s, old in
                              zip(out["Original"], out["Shown as"], grid["Shown as"]) if s != old})
                st.rerun()
        st.caption("Renames apply everywhere the exact text appears. Clear a box to go back. "
                   "Texts with dates in them change each period, so rename those per period.")
        if renamed and st.button("Undo all renames", key="tx_reset"):
            ui_text.reset()
            st.rerun()


if st.query_params.get("video"):
    video_page(st.query_params["video"])
elif view == "All channels":
    all_channels_view()
elif view == "Single channel":
    single_channel_view(channel_id)
elif view == "Teachers":
    teachers_view()
elif view == "Competitors":
    competitors_view()
else:
    daily_report_view()

if rename_slot is not None:
    rename_panel(rename_slot)
if st.session_state.get("ui_mode"):
    import ui_edit
    ui_edit.panel(ui_slot)

