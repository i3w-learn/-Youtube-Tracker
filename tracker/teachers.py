"""Who teaches in a video, read from its title.

Titles usually end like "... | NEET 2027 | Sunil Sir" or "... | Dr. Shipra Tiwari".
teachers.json merges spelling variants into one name; a teacher typed by hand in the
dashboard's edit mode (table video_teacher) wins over the title.
A video can have two teachers ("Tamsa and Chelsy Ma'am"): it then counts for both.
"""
import json
import re

from . import db
from .config import ROOT

FILE = ROOT / "teachers.json"
UNKNOWN = "Unknown"

_HON = r"(?i:sir|ma['’]?am|mam|madam|sensei)"
_NAME = r"[A-Z][a-zA-Z]+"
# "Shipra Ma'am", "Sanjay Arya Sir", "Dr. Shipra Ma'am"
_WITH_HON = re.compile(rf"(?:D[rR](?:\.\s*|\s+))?({_NAME}(?:\s+{_NAME})?)\s+{_HON}\b")
# "Tamsa and Chelsy Ma'am", "Misbah Sir & Anwar Sir" (second one is caught by _WITH_HON)
_PAIR = re.compile(rf"({_NAME})\s+(?i:and|&)\s+(?:D[rR](?:\.\s*|\s+))?({_NAME})\s+{_HON}\b")
# "Dr. Shipra Tiwari", "Dr.Shipra", "Dr Chelsy"
_DR = re.compile(rf"\bD[rR](?:\.\s*|\s+)({_NAME}(?:\s+{_NAME})?)")
_STOP = {"by", "with", "ft", "feat", "series", "pattern", "updated", "and", "the", "of", "for",
         "neet", "class", "boards", "board", "cbse", "icse", "jee", "live", "new", "full", "one", "shot",
         "best", "every", "all", "complete", "mission", "batch", "hacker", "vijay", "pyqs", "ncert",
         "sir", "mam", "maam", "ma'am", "madam", "sensei", "dr", "dear", "her", "his", "called", "meet",
         "math", "maths", "physics", "chemistry", "biology", "botany", "zoology", "science", "english",
         "hindi", "questions", "question", "oneshot", "bahar", "teacher", "our", "your", "my"}


def load_aliases() -> dict[str, str]:
    """spelling (lower case) -> name to show."""
    try:
        data = json.loads(FILE.read_text(encoding="utf-8"))["teachers"]
    except (OSError, ValueError, KeyError):
        return {}
    return {a.lower(): name for name, aliases in data.items() for a in aliases}


def former() -> set[str]:
    """Teachers no longer with us (teachers.json 'former'), hidden on the Teachers page by default."""
    try:
        return set(json.loads(FILE.read_text(encoding="utf-8")).get("former", []))
    except (OSError, ValueError):
        return set()


def _clean(title: str) -> str:
    t = re.sub(r"#\S+", " ", title or "")           # hashtags
    t = re.sub(r"[^\w\s.'’&|-]", " ", t)              # emojis and symbols
    return re.sub(r"\s+", " ", t)


def _canon(raw: str, aliases: dict, hon: str = "") -> str | None:
    words = [w for w in raw.split() if w.lower() not in _STOP]
    if not words:
        return None
    full = " ".join(words).lower()
    if full in aliases:
        return aliases[full]
    for w in words:
        if w.lower() in aliases:
            return aliases[w.lower()]
    # Not in the list: show the name as written, with a tidy Sir / Ma'am
    h = hon.lower()
    suffix = " Sir" if h.startswith("sir") else " Sensei" if h.startswith("sensei") else " Ma'am" if h else ""
    return " ".join(w.capitalize() for w in words) + suffix


def from_title(title: str, aliases: dict | None = None) -> list[str]:
    """Teachers named in a title, in order, without repeats. [] if none found."""
    aliases = load_aliases() if aliases is None else aliases
    t = _clean(title)
    found: list[str] = []

    def add(name):
        if name and name not in found:
            found.append(name)

    for m in _PAIR.finditer(t):
        add(_canon(m.group(1), aliases, "ma'am"))
    for m in re.finditer(rf"{_WITH_HON.pattern}", t):
        hon = re.search(_HON + r"\b", t[m.end(1):m.end()])
        add(_canon(m.group(1), aliases, hon.group(0) if hon else ""))
    for m in _DR.finditer(t):
        add(_canon(m.group(1), aliases))
    low = t.lower()
    for a, name in aliases.items():  # full names written without Sir / Ma'am, e.g. "| Tushar Patel"
        if " " in a and re.search(rf"\b{re.escape(a)}\b", low):
            add(name)
    return found


def _ensure(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS video_teacher (video_id TEXT PRIMARY KEY, teacher TEXT, "
                 "edited_at TEXT DEFAULT CURRENT_TIMESTAMP)")


def manual() -> dict[str, str]:
    """video_id -> teacher(s) typed by hand ("A, B" for two)."""
    with db.session() as conn:
        _ensure(conn)
        return {r[0]: r[1] for r in conn.execute("SELECT video_id, teacher FROM video_teacher")}


def set_manual(values: dict[str, str | None]) -> None:
    """values: video_id -> teacher text; empty or None goes back to the title."""
    with db.session() as conn:
        _ensure(conn)
        for vid, name in values.items():
            if name is None or not str(name).strip():
                conn.execute("DELETE FROM video_teacher WHERE video_id=?", (vid,))
            else:
                conn.execute("INSERT OR REPLACE INTO video_teacher (video_id, teacher) VALUES (?, ?)",
                             (vid, str(name).strip()))


def _texts(ids) -> dict[str, tuple[str, str]]:
    try:
        with db.session() as conn:
            return {r[0]: (r[1] or "", r[2] or "[]") for r in conn.execute("SELECT * FROM video_text")}
    except Exception:
        return {}


def from_description(desc: str, tags_json: str, aliases: dict) -> list[str]:
    """Teachers named in the top of the description or in the tags. Only names already in
    teachers.json count here: descriptions mention books, batches and promos too."""
    known = set(aliases.values())
    found = []
    parts = (desc or "").split("\n")[:6]
    try:
        parts += json.loads(tags_json or "[]")
    except ValueError:
        pass
    for p in parts:
        for n in from_title(p, aliases):
            if n in known and n not in found:
                found.append(n)
    return found


_MEMO = globals().get("_MEMO") or {"key": None, "res": {}}  # kept across reloads  # (video_id, title) -> (teachers, source); reset when anything it depends on changes


def _memo_key(hand: dict):
    try:
        mtime = FILE.stat().st_mtime
    except OSError:
        mtime = None
    try:
        with db.session() as conn:
            n = conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(description)), 0) FROM video_text").fetchone()
    except Exception:
        n = None
    return mtime, tuple(sorted(hand.items())), n


def teachers_of(videos: list[tuple[str, str]], with_source: bool = False):
    """[(video_id, title)] -> video_id -> teachers. Order: typed by hand, else from the title,
    else from the description/tags, else [Unknown]. with_source=True also returns video_id -> source.
    Results are remembered until teachers.json, a hand-typed teacher or the descriptions change."""
    hand = manual()
    key = _memo_key(hand)
    if _MEMO["key"] != key:
        _MEMO["key"], _MEMO["res"] = key, {}
    res = _MEMO["res"]
    aliases = texts = None
    out, src = {}, {}
    for vid, title in videos:
        k = (vid, title)
        if k not in res:
            if aliases is None:
                aliases, texts = load_aliases(), _texts(None)
            if vid in hand:
                r = ([n.strip() for n in hand[vid].split(",") if n.strip()] or [UNKNOWN], "By hand")
            else:
                t = from_title(title, aliases)
                d = [] if t else (from_description(*texts[vid], aliases) if vid in texts else [])
                r = (t, "Title") if t else ((d, "Description") if d else ([UNKNOWN], ""))
            res[k] = r
        out[vid], src[vid] = res[k]
    return (out, src) if with_source else out
