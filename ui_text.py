"""Change the dashboard's look without code: rename any text, hide any element, hide parts of charts.

Reusable in any Streamlit app: call `install()` once and `start_run()` at the top of each run
(and `set_screen(name)` when the page changes). Streamlit's element functions are wrapped, so
every title, metric, chart, table, tab and widget label goes through here.

Stored in the app's SQLite database:
  ui_text   (original -> shown)          renames, applied wherever the exact text appears
  ui_layout (element id, part, label)    hidden elements (part '') and hidden chart parts
An element's id is screen + kind + its original title/label (+ a counter for repeats), so it
stays the same across runs and periods.
"""
import functools
import hashlib
import re

import pandas as pd
import streamlit as st
from streamlit.delta_generator import DeltaGenerator as DG

from tracker import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS ui_text (original TEXT PRIMARY KEY, shown TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ui_layout (id TEXT NOT NULL, part TEXT NOT NULL DEFAULT '', label TEXT,
                                      PRIMARY KEY (id, part));
"""
_SKIP = re.compile(r"^[\d\s.,:%+\-−–/()]*$|^\d{4}-\d{2}-\d{2}")  # numbers, dates: not UI text
HIDEABLE = ("title", "header", "subheader", "caption", "markdown", "info", "warning",
            "metric", "plotly_chart", "dataframe")


# --------------------------------------------------------------------------- storage
def _conn():
    conn = db.connect()
    conn.executescript(SCHEMA)
    return conn


def _run(sql_list):
    conn = _conn()
    try:
        for sql, params in sql_list:
            conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def load() -> dict[str, str]:
    conn = _conn()
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT original, shown FROM ui_text")}
    finally:
        conn.close()


def save(values: dict[str, str | None]) -> None:
    """{original: shown}; empty or unchanged removes the rename."""
    _run([("DELETE FROM ui_text WHERE original=?", (o,)) if s in (None, "") or s == o else
          ("INSERT INTO ui_text (original, shown) VALUES (?,?) "
           "ON CONFLICT (original) DO UPDATE SET shown=excluded.shown", (o, s))
          for o, s in values.items()])


def reset() -> None:
    _run([("DELETE FROM ui_text", ())])


def hidden_list() -> list[dict]:
    conn = _conn()
    try:
        return [dict(id=r[0], part=r[1], label=r[2]) for r in conn.execute("SELECT id, part, label FROM ui_layout")]
    finally:
        conn.close()


def hide(eid: str, part: str = "", label: str = "") -> None:
    _run([("INSERT OR REPLACE INTO ui_layout (id, part, label) VALUES (?,?,?)", (eid, part, label))])


def unhide(items: list[tuple[str, str]] | None = None) -> None:
    """items: [(id, part)]; None = show everything again."""
    if items is None:
        _run([("DELETE FROM ui_layout", ())])
    else:
        _run([("DELETE FROM ui_layout WHERE id=? AND part=?", it) for it in items])


# --------------------------------------------------------------------------- per run
def start_run() -> None:
    """Call at the top of every run."""
    s = st.session_state
    s["_tx"] = load()
    s["_tx_seen"] = {}
    s["_tx_off"] = False
    s["_ui_screen"] = "sidebar"
    s["_ui_count"] = {}
    s["_ui_ids"] = {}
    hid = hidden_list()
    s["_ui_hidden"] = {h["id"] for h in hid if not h["part"]}
    s["_ui_parts"] = {}
    for h in hid:
        if h["part"]:
            s["_ui_parts"].setdefault(h["id"], set()).add(h["part"])


def set_screen(name: str) -> None:
    st.session_state["_ui_screen"] = name


def seen() -> list[str]:
    return list(st.session_state.get("_tx_seen", {}))


def element_labels() -> dict[str, str]:
    """id -> readable label of every hideable element shown this run."""
    return dict(st.session_state.get("_ui_ids", {}))


def _editing() -> bool:
    s = st.session_state
    return bool(s.get("edit_mode") or s.get("ui_mode"))


def tx(s, register: bool = True):
    """The text as it should be shown (renamed if the user renamed it)."""
    if not isinstance(s, str) or not s.strip():
        return s
    state = st.session_state
    if register and not state.get("_tx_off") and _editing() and not _SKIP.match(s):
        state.setdefault("_tx_seen", {})[s] = None
    return state.get("_tx", {}).get(s, s)


def original_of(shown: str) -> str:
    """The original text behind a text as shown (reverse of the renames)."""
    for o, s in st.session_state.get("_tx", {}).items():
        if s == shown:
            return o
    return shown


class off:
    """`with ui_text.off():` texts shown inside aren't listed, renamed or hideable (edit panels)."""
    def __enter__(self):
        st.session_state["_tx_off"] = True

    def __exit__(self, *exc):
        st.session_state["_tx_off"] = False


def _active() -> bool:
    return not st.session_state.get("_tx_off")


# --------------------------------------------------------------------------- charts
def _is_cat(v) -> bool:
    return isinstance(v, str) and not _SKIP.match(v)


def drop_parts(fig, parts: set[str]):
    """Remove chart parts by their original name: a pie slice / bar category, or a whole series."""
    import numpy as np
    new = []
    for tr in fig.data:
        if getattr(tr, "name", None) in parts:
            continue
        j = tr.to_plotly_json()
        n, keep = None, None
        for attr in ("labels", "y", "x"):
            vals = j.get(attr)
            if vals is not None and len(vals) and all(_is_cat(v) for v in vals):
                n = len(vals)
                keep = [i for i, v in enumerate(vals) if v not in parts]
                break
        if keep is not None and len(keep) < n:
            def cut(d):
                for k, v in list(d.items()):
                    if isinstance(v, (list, tuple, np.ndarray)) and len(v) == n:
                        d[k] = [v[i] for i in keep]
                    elif isinstance(v, dict):
                        cut(v)
            cut(j)
            tr = type(tr)(j)
        new.append(tr)
    fig.data = ()
    for tr in new:
        fig.add_trace(tr)
    return fig


def tx_fig(fig):
    """Plotly figure: title, axis/legend titles, trace names and category labels."""
    lay = fig.layout
    if lay.title and lay.title.text:
        lay.title.text = tx(lay.title.text)
    for ax in (lay.xaxis, lay.yaxis):
        if ax and ax.title and ax.title.text:
            ax.title.text = tx(ax.title.text)
    if lay.legend and lay.legend.title and lay.legend.title.text:
        lay.legend.title.text = tx(lay.legend.title.text)
    # Hover numbers: thousands separators, at most 1 decimal, no trailing zeros (9188.75 -> 9,188.8)
    for ax_name, attr in (("xaxis", "x"), ("yaxis", "y")):
        ax = getattr(lay, ax_name, None)
        if ax is None or ax.hoverformat or ax.type in ("date", "category"):
            continue
        numeric = False
        for tr in fig.data:
            vals = getattr(tr, attr, None)
            if vals is not None and len(vals) and pd.api.types.is_number(list(vals)[0]) \
                    and not isinstance(list(vals)[0], bool):
                numeric = True
                break
        if numeric:
            ax.hoverformat = ",.1~f"
    for tr in fig.data:
        if getattr(tr, "name", None):
            tr.name = tx(tr.name)
        for attr in ("labels", "x", "y"):
            vals = getattr(tr, attr, None)
            if vals is None or len(vals) > 60:
                continue
            vals = list(vals)
            if vals and all(isinstance(v, str) for v in vals):
                setattr(tr, attr, [tx(v) for v in vals])
    return fig


# --------------------------------------------------------------------------- tables
def _cols(data):
    df = getattr(data, "data", data)  # Styler keeps its frame in .data
    return list(getattr(df, "columns", []))


def _with_labels(data, kw):
    """Rename table headers through column_config labels, so the data itself is untouched."""
    cfg = dict(kw.get("column_config") or {})
    for col in _cols(data):
        if not isinstance(col, str):
            continue
        new = tx(col)
        if new != col:
            c = cfg.get(col)
            c = dict(c) if isinstance(c, dict) else {}
            c["label"] = new
            cfg[col] = c
    if cfg:
        kw["column_config"] = cfg
    return kw


def _cells(data):
    df = getattr(data, "data", data)
    ren = st.session_state.get("_tx", {})
    if not ren or not hasattr(df, "columns"):
        return data
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].map(lambda v: ren.get(v, v) if isinstance(v, str) else v)
    return data


_WHOLE = re.compile(r"views|subs|subscriber|likes|comments|shares|impressions|uploads|videos|count|teachers|"
                    r"channels|#|lives|shorts|minutes|seconds|rank", re.I)
_KEEP = re.compile(r"per 1,?000|per 1k|ctr|rate", re.I)  # small ratios: keep 1 decimal even if the name says views


def _number_formats(data, kw, round_data: bool):
    """Default number display for every table: whole numbers for counts (views, subs, ...) and for
    columns that only hold whole numbers, at most 1 decimal otherwise. Columns that already have a
    format (or a progress bar, link, ...) are left alone. Rounds a copy of the data, never the caller's."""
    styler = hasattr(data, "data") and hasattr(data, "applymap" if hasattr(data, "applymap") else "map")
    df = data.data if styler else data
    if not hasattr(df, "columns"):
        return data, kw
    cfg = dict(kw.get("column_config") or {})
    changed = {}
    for col in df.columns:
        if not isinstance(col, str):
            continue
        s = df[col]
        if not pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s):
            continue
        c = cfg.get(col)
        if c is not None and not isinstance(c, dict):
            continue
        tc = (c or {}).get("type_config") or {}
        if c and (tc.get("type") not in (None, "number") or tc.get("format") not in (None, "localized")):
            continue  # its own printf format (e.g. "%.0f%%"), a progress bar, a link, ...
        vals = s.dropna()
        whole = vals.empty or bool(((vals - vals.round()).abs() < 1e-9).all())
        dec = 0 if (whole or (_WHOLE.search(col) and not _KEEP.search(col))) else 1
        if round_data and not whole:
            changed[col] = s.round(dec)
        new = dict(c or {})
        new["type_config"] = {**tc, "type": "number", "format": "localized" if round_data else f"%.{dec}f"}
        cfg[col] = new
    if cfg:
        kw["column_config"] = cfg
    if changed:
        df = df.copy()
        for col, s in changed.items():
            df[col] = s
        if styler:
            data.data = df  # the Styler reads its data when drawn; the caller's frame stays unrounded
        else:
            data = df
    return data, kw


def _table(a, kw, cells=True):
    data = a[0] if a else kw.get("data")
    try:
        data, kw = _number_formats(data, kw, round_data=cells)  # data_editor (cells=False): format only
        if a:
            a[0] = data
        elif "data" in kw:
            kw["data"] = data
    except Exception:
        pass
    kw = _with_labels(data, kw)
    if cells and data is not None and st.session_state.get("_tx"):
        if hasattr(data, "copy") and not hasattr(data, "data"):  # DataFrame: don't change the caller's copy
            data = data.copy()
            if a:
                a[0] = data
            else:
                kw["data"] = data
        _cells(data)
    return a, kw


# --------------------------------------------------------------------------- element ids
def _label(name, a, kw) -> str:
    """The element's original title/label, before renaming."""
    first = a[0] if a else kw.get("body", kw.get("label", kw.get("figure_or_data", kw.get("data"))))
    if name == "plotly_chart":
        t = getattr(getattr(getattr(first, "layout", None), "title", None), "text", None)
        return t or "chart"
    if name == "dataframe":
        cols = [str(c) for c in _cols(first)[:3]]
        return "table: " + ", ".join(cols)
    return str(first)[:120] if first is not None else name


def _element_id(name, label) -> str:
    s = st.session_state
    base = f"{s.get('_ui_screen', '')}|{name}|{label}"
    count = s.setdefault("_ui_count", {})
    count[base] = count.get(base, 0) + 1
    eid = hashlib.md5(f"{base}|{count[base]}".encode()).hexdigest()[:12]
    kind = {"plotly_chart": "Chart", "dataframe": "Table", "metric": "Card"}.get(name, "Text")
    shown = str(tx(label, register=False)).replace("**", "").replace("`", "")
    s.setdefault("_ui_ids", {})[eid] = f"{kind}: {shown[:80]}"
    return eid


# --------------------------------------------------------------------------- wrapping
def _wrap(name, fn):
    orig = getattr(DG, f"_orig_{name}", None) or getattr(DG, name)
    setattr(DG, f"_orig_{name}", orig)

    @functools.wraps(orig)
    def patched(self, *a, **kw):
        if not _active():
            return orig(self, *a, **kw)
        a = list(a)
        target = self
        if name in HIDEABLE:
            eid = _element_id(name, _label(name, a, kw))
            if eid in st.session_state.get("_ui_hidden", ()):
                return None
            parts = st.session_state.get("_ui_parts", {}).get(eid)
            if parts and name == "plotly_chart" and a:
                a[0] = drop_parts(a[0], parts)
            if st.session_state.get("ui_mode"):
                target = self.container(key=f"ui_{eid}")  # lets the page find the element by id
        a, kw = fn(a, kw)
        return orig(target, *a, **kw)
    setattr(DG, name, patched)


def _first(a, kw, key="label"):
    if a:
        a[0] = tx(a[0])
    elif key in kw:
        kw[key] = tx(kw[key])
    if isinstance(kw.get("help"), str):
        kw["help"] = tx(kw["help"])
    return a, kw


def _choice(a, kw):
    a, kw = _first(a, kw)
    ff = kw.get("format_func") or str
    kw["format_func"] = lambda o, ff=ff: tx(ff(o))
    return a, kw


WRAPPED = ("title", "header", "subheader", "caption", "markdown", "info", "warning", "success", "metric",
           "expander", "popover", "checkbox", "button", "number_input", "date_input", "text_input",
           "text_area", "download_button", "form_submit_button", "radio", "selectbox", "tabs",
           "plotly_chart", "dataframe", "data_editor")


def install() -> None:
    """Wrap Streamlit's element functions (safe to call on every run)."""
    for n in ("title", "header", "subheader", "caption", "markdown", "info", "warning", "success"):
        _wrap(n, lambda a, kw: _first(a, kw, "body"))
    for n in ("metric", "expander", "popover", "checkbox", "button", "number_input", "date_input",
              "text_input", "text_area", "download_button", "form_submit_button"):
        _wrap(n, _first)
    for n in ("radio", "selectbox"):
        _wrap(n, _choice)
    _wrap("tabs", lambda a, kw: ([[tx(t) for t in a[0]]] + a[1:], kw) if a else (a, kw))
    _wrap("plotly_chart", lambda a, kw: ([tx_fig(a[0])] + a[1:], kw) if a else (a, kw))
    _wrap("dataframe", _table)
    _wrap("data_editor", lambda a, kw: _table(a, kw, cells=False))  # edits must come back unchanged
    # st.title(...) etc. are bound to the main container at import: point them at the wrapped ones
    main = st.title.__self__
    for n in WRAPPED:
        setattr(st, n, getattr(main, n))
