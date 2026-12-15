"""UI edit mode: change the dashboard by clicking on it (works with ui_text.py).

  * Double-click any text (titles, labels, card names, chart titles, legend and axis names) to rename it.
  * Hover a chart, table, card or text block and click "Hide" to remove it.
  * Click a chart part (a slice, bar or legend entry) to hide just that part.
  * The sidebar lists everything hidden, to bring it back.

Reusable: in another Streamlit app, call ui_text.install()/start_run() and, when
st.session_state.ui_mode is on, ui_edit.panel() at the end of the run.
"""
import re

import streamlit as st

import ui_text

_JS = r"""
export default function (component) {
  const { data, setTriggerValue } = component
  const S = window.__uiEdit || (window.__uiEdit = {})
  S.send = (cmd) => setTriggerValue("cmd", { ...cmd, ts: Date.now() })
  S.labels = (data && data.labels) || {}
  if (!S.ready) setup(S)
  return () => teardown(S)
}

const BLUE = "#2563eb"
const CSS = `
body.ui-edit [class*="st-key-ui_"] { outline: 1px dashed transparent; outline-offset: 3px; border-radius: 6px }
body.ui-edit [class*="st-key-ui_"]:hover { outline-color: rgba(37,99,235,.55) }
body.ui-edit h1, body.ui-edit h2, body.ui-edit h3, body.ui-edit [data-testid="stMarkdownContainer"] p,
body.ui-edit [data-testid="stMetricLabel"], body.ui-edit .gtitle, body.ui-edit .legendtext,
body.ui-edit .ytick text, body.ui-edit .xtick text, body.ui-edit .slicetext { cursor: text }
#ui-bar { position: fixed; z-index: 100000; display: none; gap: 6px; align-items: center;
  background: #fff; border: 1px solid #d0d7de; border-radius: 8px; padding: 4px 6px;
  box-shadow: 0 4px 14px rgba(0,0,0,.12); font: 13px/1.3 system-ui, sans-serif; color: #24292f; max-width: 420px }
#ui-bar button { border: 1px solid #d0d7de; background: #f6f8fa; border-radius: 6px; padding: 3px 8px;
  cursor: pointer; font: inherit; white-space: nowrap }
#ui-bar button.danger { color: #cf222e } #ui-bar button.go { background: ${BLUE}; color: #fff; border-color: ${BLUE} }
#ui-bar .lbl { color: #57606a; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 200px }
#ui-bar input { font: inherit; padding: 3px 6px; border: 1px solid ${BLUE}; border-radius: 6px; min-width: 240px }
`

function setup(S) {
  S.ready = true
  document.body.classList.add("ui-edit")
  S.style = document.createElement("style"); S.style.textContent = CSS; document.head.appendChild(S.style)
  S.bar = document.createElement("div"); S.bar.id = "ui-bar"; document.body.appendChild(S.bar)
  S.pinned = false

  const place = (x, y) => {
    const w = S.bar.offsetWidth || 200
    S.bar.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + "px"
    S.bar.style.top = Math.max(8, y) + "px"
  }
  const close = () => { S.pinned = false; S.bar.style.display = "none"; S.hoverId = null }
  const idOf = (el) => {
    const c = [...el.classList].find(c => c.startsWith("st-key-ui_"))
    return c ? c.slice("st-key-ui_".length) : null
  }
  S.close = close

  // Hover: a small "Hide" bar on the element under the mouse
  S.onMove = (e) => {
    if (S.pinned || S.bar.contains(e.target)) return
    const el = e.target.closest && e.target.closest('[class*="st-key-ui_"]')
    if (!el) { close(); return }
    const id = idOf(el)
    if (id === S.hoverId) return
    S.hoverId = id
    const r = el.getBoundingClientRect()
    S.bar.innerHTML = ""
    const lbl = document.createElement("span"); lbl.className = "lbl"; lbl.textContent = S.labels[id] || ""
    const b = document.createElement("button"); b.className = "danger"; b.textContent = "🗑 Hide"
    b.onclick = () => { S.send({ op: "hide", id, label: S.labels[id] || "" }); close() }
    S.bar.append(lbl, b); S.bar.style.display = "flex"
    place(r.right - S.bar.offsetWidth, r.top - S.bar.offsetHeight - 4)
  }

  // Double-click: rename the text under the mouse
  S.onDbl = (e) => {
    if (S.bar.contains(e.target)) return
    let el = e.target
    const plot = el.closest && el.closest(".js-plotly-plot")
    if (plot || (el.closest && el.closest("svg"))) {
      // Chart text ignores the mouse, so find the label line under the pointer ourselves
      const root = plot || el.closest("svg")
      let best = null, area = Infinity
      root.querySelectorAll("text, tspan.line").forEach((t) => {
        const r = t.getBoundingClientRect()
        if (!r.width || e.clientX < r.left - 3 || e.clientX > r.right + 3 || e.clientY < r.top - 3 || e.clientY > r.bottom + 3) return
        const a = r.width * r.height
        if (t.querySelector && t.querySelector("tspan.line")) return  // multi-line label: use the line itself
        if (a < area) { best = t; area = a }
      })
      if (!best) return
      el = best
    } else {
      el = el.closest('h1,h2,h3,h4,p,li,label,summary,button,[data-testid="stMetricLabel"]') || el
    }
    const text = (el.textContent || "").replace(/\s+/g, " ").trim()
    if (!text || text.length > 400) return
    e.preventDefault(); e.stopPropagation()
    const sel = window.getSelection && window.getSelection(); if (sel) sel.removeAllRanges()
    S.pinned = true
    S.bar.innerHTML = ""
    const inp = document.createElement("input"); inp.value = text
    const ok = document.createElement("button"); ok.className = "go"; ok.textContent = "Save"
    const no = document.createElement("button"); no.textContent = "Cancel"
    const save = () => { if (inp.value.trim() !== text) S.send({ op: "rename", text, value: inp.value.trim() }); close() }
    ok.onclick = save; no.onclick = close
    inp.onkeydown = (k) => { if (k.key === "Enter") save(); if (k.key === "Escape") close() }
    S.bar.append(inp, ok, no); S.bar.style.display = "flex"
    const r = el.getBoundingClientRect(); place(r.left, r.bottom + 4)
    inp.focus(); inp.select()
  }

  // Click on a chart part (slice / bar / point) or legend entry: offer to hide it
  const offer = (gd, opts, ev) => {
    const box = gd.closest('[class*="st-key-ui_"]'); if (!box) return
    const id = idOf(box)
    S.pinned = true; S.bar.innerHTML = ""
    opts.forEach(([what, value]) => {
      const b = document.createElement("button"); b.className = "danger"; b.textContent = `Hide ${what} “${value}”`
      b.onclick = () => { S.send({ op: "hide_part", id, value, label: (S.labels[id] || "") + " → " + value }); close() }
      S.bar.append(b)
    })
    const no = document.createElement("button"); no.textContent = "Cancel"; no.onclick = close
    S.bar.append(no); S.bar.style.display = "flex"
    const x = ev && ev.clientX != null ? ev.clientX : gd.getBoundingClientRect().left + 20
    const y = ev && ev.clientY != null ? ev.clientY : gd.getBoundingClientRect().top + 20
    place(x + 8, y + 8)
  }
  const isCat = (v) => typeof v === "string" && !/^\d{4}-\d{2}-\d{2}/.test(v) && !/^[\d\s.,:%+\-]*$/.test(v)
  S.bind = () => {
    document.querySelectorAll(".js-plotly-plot").forEach((gd) => {
      if (gd.__uiBound || typeof gd.on !== "function") return
      gd.__uiBound = true
      gd.on("plotly_click", (ev) => {
        const p = ev.points && ev.points[0]; if (!p) return
        const opts = []
        if (isCat(p.label)) opts.push(["", p.label])
        else if (isCat(p.y)) opts.push(["", p.y])
        else if (isCat(p.x)) opts.push(["", p.x])
        const name = p.data && p.data.name
        if (name && (gd.data || []).length > 1 && !opts.some(o => o[1] === name)) opts.push(["series", name])
        if (opts.length) offer(gd, opts, ev.event)
      })
      gd.on("plotly_legendclick", (ev) => {
        const name = ev.data && ev.data[ev.curveNumber] && ev.data[ev.curveNumber].name
        if (isCat(name)) offer(gd, [["series", name]], ev.event)
        return false   // don't toggle the series
      })
    })
  }
  S.timer = setInterval(S.bind, 700)
  S.onKey = (e) => { if (e.key === "Escape") close() }
  document.addEventListener("mousemove", S.onMove, true)
  document.addEventListener("dblclick", S.onDbl, true)
  document.addEventListener("keydown", S.onKey, true)
}

function teardown(S) {
  if (!S.ready) return
  S.ready = false
  clearInterval(S.timer)
  document.removeEventListener("mousemove", S.onMove, true)
  document.removeEventListener("dblclick", S.onDbl, true)
  document.removeEventListener("keydown", S.onKey, true)
  document.body.classList.remove("ui-edit")
  S.style && S.style.remove(); S.bar && S.bar.remove()
  document.querySelectorAll(".js-plotly-plot").forEach((gd) => { gd.__uiBound = false })
}
"""

_COMPONENT = st.components.v2.component("ui_edit_mode", html="<span></span>", js=_JS)

_MARK = re.compile(r"\*\*|__|`|^#+\s*|^[>\-*]\s+")


def _plain(s: str) -> str:
    """Markdown text as the page shows it."""
    return re.sub(r"\s+", " ", _MARK.sub("", s)).strip()


def _resolve(dom_text: str) -> str:
    """Which original text the user double-clicked (the page shows renamed, unformatted text)."""
    shown = st.session_state.get("_tx", {})
    target = _plain(dom_text)
    for orig in ui_text.seen():
        if _plain(shown.get(orig, orig)) == target:
            return orig
    return ui_text.original_of(dom_text)


def _on_cmd():
    cmd = (st.session_state.get("ui_edit") or {}).get("cmd")
    if not cmd:
        return
    op = cmd.get("op")
    if op == "rename":
        orig = _resolve(cmd["text"])
        new = cmd.get("value", "")
        old_shown = st.session_state.get("_tx", {}).get(orig, orig)
        core = _plain(old_shown)
        if new and core and core != old_shown and core in old_shown:   # keep **bold** etc. around it
            new = old_shown.replace(core, new, 1)
        ui_text.save({orig: new or None})
        st.session_state.flash = "Renamed."
    elif op == "hide":
        ui_text.hide(cmd["id"], "", cmd.get("label", ""))
        st.session_state.flash = "Hidden. Bring it back from “Hidden items” in the sidebar."
    elif op == "hide_part":
        ui_text.hide(cmd["id"], ui_text.original_of(cmd["value"]), cmd.get("label", ""))
        st.session_state.flash = f"Hid “{cmd['value']}”."


def panel(where=None):
    """Mount the page helper and show the sidebar panel (call at the end of the run, in UI mode)."""
    where = where or st.sidebar
    with ui_text.off(), where:
        _COMPONENT(key="ui_edit", data={"labels": ui_text.element_labels()}, on_cmd_change=_on_cmd,
                   height=0)
        hid = ui_text.hidden_list()
        with st.expander(f"Hidden items ({len(hid)})", expanded=False):
            if not hid:
                st.caption("Nothing hidden. Hover anything and click 🗑 Hide.")
            else:
                import pandas as pd
                df = pd.DataFrame(hid)
                df["show"] = False
                out = st.data_editor(df[["show", "label"]], hide_index=True, disabled=["label"],
                                     column_config={"show": st.column_config.CheckboxColumn("Show again"),
                                                    "label": "Item"}, key="ui_hidden_grid")
                pick = [(r.id, r.part) for r, s in zip(df.itertuples(), out["show"]) if s]
                c1, c2 = st.columns(2)
                if c1.button("Show ticked", disabled=not pick, key="ui_unhide"):
                    ui_text.unhide(pick)
                    st.rerun()
                if c2.button("Show all", key="ui_unhide_all"):
                    ui_text.unhide()
                    st.rerun()
