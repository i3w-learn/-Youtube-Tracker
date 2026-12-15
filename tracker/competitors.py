"""Competitor channels: public numbers only (subscribers, total views, each recent video's views).

Once a day: one snapshot per competitor channel and of every upload from the last 90 days
(1 API unit per 50 uploads, twice; at most 2,000 uploads per channel). Views gained = difference between two days' snapshots,
so growth numbers fill in over the first week.
"""
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from googleapiclient.discovery import build

from . import db
from .auth import load_credentials
from .config import ROOT, TOKENS_DIR

log = logging.getLogger("tracker")
FILE = ROOT / "competitors.json"
IST = timezone(timedelta(hours=5, minutes=30))
WINDOW_DAYS = 90       # track uploads published in the last 90 days
MAX_UPLOADS = 2000     # safety cap per channel

SCHEMA = """
CREATE TABLE IF NOT EXISTS comp_channels (channel_id TEXT PRIMARY KEY, title TEXT, handle TEXT, segment TEXT,
    uploads_playlist TEXT);
CREATE TABLE IF NOT EXISTS comp_snapshots (channel_id TEXT, day TEXT, subscribers INTEGER, views INTEGER,
    video_count INTEGER, PRIMARY KEY (channel_id, day));
CREATE TABLE IF NOT EXISTS comp_videos (video_id TEXT PRIMARY KEY, channel_id TEXT, title TEXT, published_at TEXT,
    duration TEXT);
CREATE TABLE IF NOT EXISTS comp_video_snaps (video_id TEXT, day TEXT, views INTEGER, likes INTEGER, comments INTEGER,
    PRIMARY KEY (video_id, day));
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(comp_videos)")]
    if "content_type" not in cols:  # "liveStream" for past live streams; Shorts are told apart by length
        conn.execute("ALTER TABLE comp_videos ADD COLUMN content_type TEXT")


def load_list() -> list[dict]:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))["competitors"]
    except (OSError, ValueError, KeyError):
        return []


def _client():
    """Any signed-in channel's token can read public data."""
    for p in sorted(TOKENS_DIR.glob("*.json")):
        try:
            return build("youtube", "v3", credentials=load_credentials(p.stem), cache_discovery=False)
        except Exception:
            continue
    raise RuntimeError("No working channel token to read public YouTube data with.")


def _int(v):
    return int(v) if v is not None else None


def collect() -> int:
    """Snapshot every competitor. Returns the number that failed."""
    comps = load_list()
    if not comps:
        return 0
    yt = _client()
    day = datetime.now(IST).date().isoformat()
    failed = 0
    with db.session() as conn:
        ensure(conn)
        for c in comps:
            try:
                key = {"forHandle": c["handle"]} if c.get("handle") and not c.get("id") else {"id": c["id"]}
                items = yt.channels().list(part="snippet,statistics,contentDetails", **key).execute().get("items", [])
                if not items:
                    log.warning("competitor not found: %s", c)
                    failed += 1
                    continue
                ch = items[0]
                cid, st = ch["id"], ch["statistics"]
                uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]
                conn.execute("INSERT OR REPLACE INTO comp_channels VALUES (?,?,?,?,?)",
                             (cid, ch["snippet"]["title"], ch["snippet"].get("customUrl"), c.get("segment"), uploads))
                conn.execute("INSERT OR REPLACE INTO comp_snapshots VALUES (?,?,?,?,?)",
                             (cid, day, _int(st.get("subscriberCount")), _int(st.get("viewCount")),
                              _int(st.get("videoCount"))))
                cutoff = (datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
                ids, page = [], None
                while len(ids) < MAX_UPLOADS:
                    r = yt.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=50,
                                                pageToken=page).execute()
                    got = [i["contentDetails"] for i in r.get("items", [])]
                    recent = [g["videoId"] for g in got if (g.get("videoPublishedAt") or "9") >= cutoff]
                    ids += recent
                    page = r.get("nextPageToken")
                    if not page or not recent:  # newest first: a whole page of older uploads
                        break
                for s in range(0, len(ids), 50):
                    r = yt.videos().list(part="snippet,statistics,contentDetails,liveStreamingDetails",
                                            id=",".join(ids[s:s + 50])).execute()
                    for v in r.get("items", []):
                        stt = v.get("statistics", {})
                        conn.execute("INSERT OR REPLACE INTO comp_videos (video_id, channel_id, title, published_at, "
                                     "duration, content_type) VALUES (?,?,?,?,?,?)",
                                     (v["id"], cid, v["snippet"]["title"], v["snippet"]["publishedAt"],
                                      v["contentDetails"].get("duration"),
                                      "liveStream" if v.get("liveStreamingDetails") else None))
                        conn.execute("INSERT OR REPLACE INTO comp_video_snaps VALUES (?,?,?,?,?)",
                                     (v["id"], day, _int(stt.get("viewCount")), _int(stt.get("likeCount")),
                                      _int(stt.get("commentCount"))))
                conn.commit()
                log.info("competitor %s: %s subs, %d videos", ch["snippet"]["title"], st.get("subscriberCount"), len(ids))
            except Exception:
                log.exception("competitor failed: %s", c.get("name") or c)
                failed += 1
    return failed


# --------------------------------------------------------------------------
# Topics: which words and two-word phrases are in the titles that grow fastest
# --------------------------------------------------------------------------
_STOP = set("""
a an the and or of to in on for with by at from is are be this that these those it its you your we our i my me
how what why who when which will can do does not no yes all any more most very just now new full complete best top
part chapter lecture lec class video live session one shot oneshot day days vs v s
neet jee cbse icse board boards exam exams 2024 2025 2026 2027 2028 ncert
pw physics wallah wallah unacademy aakash allen vedantu next toppers magnet brains shobhit nirwan foundation neev
sir mam ma'am maam dr shorts short free got score aspirants neetaspirants neetaspirents first batch ready series project orientation 9th 10th 11th 12th std th
का की के है में से को और ये यह क्या नहीं हो कर पर भी तो अब एक हैं था थी गया लिए वाला वाले सब
""".split())
_TOKEN = re.compile(r"[^\s|\-–—:;,.!?()\[\]{}\"'“”‘’#@/\\+&*~`^%$=<>]+")


def _names(title: str) -> set[str]:
    """Words that are a teacher's name ("Seep Ma'am", "Dr. Harsh Gujral"): not topics."""
    from .teachers import _DR, _PAIR, _WITH_HON
    t = re.sub(r"#\S+", " ", title or "")
    out = set()
    for rx in (_WITH_HON, _PAIR, _DR):
        for m in rx.finditer(t):
            for g in m.groups():
                out |= {w.lower() for w in (g or "").split()}
    return out


def words(title: str) -> list[str]:
    t = re.sub(r"#\S+", " ", title or "")                       # hashtags
    t = re.sub(r"\b(?:ma['’]am|maam)\b", " ", t, flags=re.I)  # keep "Ma'am" in one piece, then drop it
    names = _names(title)
    toks = [x.lower() for x in _TOKEN.findall(t)]
    return [x for x in toks if any(ch.isalpha() for ch in x) and x not in _STOP and x not in names and len(x) > 1]


def phrases(title: str) -> set[str]:
    w = words(title)
    return set(w) | {f"{a} {b}" for a, b in zip(w, w[1:])}


def topics(rows: list[tuple], min_videos: int = 3, min_channels: int = 2) -> list[tuple[str, int, int, float]]:
    """rows: (title, views gained, channel_id). Returns (phrase, videos, channels, views gained), most views first.
    A phrase must show up in at least `min_channels` channels, so one channel's batch or teacher names drop out.
    A two-word phrase hides its single words when it covers most of their videos."""
    vids, views, chans = Counter(), defaultdict(float), defaultdict(set)
    for title, gained, cid in rows:
        for p in phrases(title):
            vids[p] += 1
            views[p] += gained or 0
            chans[p].add(cid)
    keep = {p for p, n in vids.items() if n >= min_videos and len(chans[p]) >= min_channels}
    out = []
    for p in keep:
        if " " not in p and any(p in q.split() and vids[q] >= 0.7 * vids[p] for q in keep if " " in q):
            continue
        out.append((p, vids[p], len(chans[p]), views[p]))
    return sorted(out, key=lambda x: -x[3])
