"""Pull data from the YouTube Data + Analytics APIs into SQLite."""
import json
import logging
from datetime import date, datetime, timedelta, timezone

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import db
from .auth import load_credentials
from .config import DEFAULT_LOOKBACK_DAYS, RECENT_VIDEO_DAYS, VIDEO_FORMATS, WINDOWS

log = logging.getLogger("tracker")


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _int(v):
    return int(v) if v is not None else None


# --------------------------------------------------------------------------
# Data API (public totals + video list)
# --------------------------------------------------------------------------

def collect_public(yt, conn, channel_id: str, captured_at: str) -> list[dict]:
    """Snapshot channel totals and every upload's stats. Returns video rows."""
    resp = yt.channels().list(part="snippet,statistics,contentDetails", id=channel_id).execute()
    ch = resp["items"][0]
    stats = ch["statistics"]
    uploads = ch["contentDetails"]["relatedPlaylists"]["uploads"]

    db.upsert(conn, "channels", [{
        "channel_id": channel_id,
        "title": ch["snippet"]["title"],
        "uploads_playlist": uploads,
    }])
    db.upsert(conn, "channel_snapshots", [{
        "channel_id": channel_id,
        "captured_at": captured_at,
        "subscribers": _int(stats.get("subscriberCount")),
        "views": _int(stats.get("viewCount")),
        "video_count": _int(stats.get("videoCount")),
    }])

    # All video IDs from the uploads playlist (1 quota unit per 50 videos).
    video_ids, page = [], None
    while True:
        r = yt.playlistItems().list(
            part="contentDetails", playlistId=uploads, maxResults=50, pageToken=page
        ).execute()
        video_ids += [i["contentDetails"]["videoId"] for i in r.get("items", [])]
        page = r.get("nextPageToken")
        if not page:
            break

    videos, snaps, texts = [], [], []
    for start in range(0, len(video_ids), 50):
        batch = video_ids[start:start + 50]
        r = yt.videos().list(
            part="snippet,statistics,contentDetails,status", id=",".join(batch)
        ).execute()
        for v in r.get("items", []):
            s = v.get("statistics", {})
            videos.append({
                "video_id": v["id"],
                "channel_id": channel_id,
                "title": v["snippet"]["title"],
                "published_at": v["snippet"]["publishedAt"],
                "duration": v["contentDetails"].get("duration"),
                "privacy": v["status"].get("privacyStatus"),
            })
            texts.append({"video_id": v["id"], "description": v["snippet"].get("description", ""),
                          "tags": json.dumps(v["snippet"].get("tags", []), ensure_ascii=False)})
            snaps.append({
                "video_id": v["id"],
                "captured_at": captured_at,
                "views": _int(s.get("viewCount")),
                "likes": _int(s.get("likeCount")),
                "comments": _int(s.get("commentCount")),
            })
    db.upsert(conn, "videos", videos)
    db.upsert(conn, "video_snapshots", snaps)
    conn.execute("CREATE TABLE IF NOT EXISTS video_text (video_id TEXT PRIMARY KEY, description TEXT, tags TEXT)")
    db.upsert(conn, "video_text", texts)  # used to find the teacher when the title has none
    log.info("  public: %s subs, %d videos snapshotted", stats.get("subscriberCount"), len(snaps))
    return videos


# --------------------------------------------------------------------------
# Analytics API (owner-only metrics)
# --------------------------------------------------------------------------

def _report(yta, start: date, end: date, metrics: str, dimensions: str, **kw) -> list[dict]:
    r = yta.reports().query(
        ids="channel==MINE",
        startDate=start.isoformat(),
        endDate=end.isoformat(),
        metrics=metrics,
        dimensions=dimensions,
        **kw,
    ).execute(num_retries=3)  # retries Google's occasional 500/429 errors
    cols = [h["name"] for h in r.get("columnHeaders", [])]
    return [dict(zip(cols, row)) for row in r.get("rows", []) or []]


def collect_analytics(yta, conn, channel_id: str, videos: list[dict], days: int) -> None:
    end = date.today()
    start = end - timedelta(days=days)

    # Channel per day
    rows = _report(
        yta, start, end,
        metrics=("views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
                 "subscribersGained,subscribersLost,likes,comments,shares"),
        dimensions="day", sort="day",
    )
    db.upsert(conn, "channel_daily", [{
        "channel_id": channel_id,
        "day": r["day"],
        "views": r["views"],
        "minutes_watched": r["estimatedMinutesWatched"],
        "avg_view_duration_s": r["averageViewDuration"],
        "avg_view_percentage": r["averageViewPercentage"],
        "subscribers_gained": r["subscribersGained"],
        "subscribers_lost": r["subscribersLost"],
        "likes": r["likes"],
        "comments": r["comments"],
        "shares": r["shares"],
        # impressions / ctr are filled by reporting.py (Reporting API only)
    } for r in rows])
    log.info("  analytics: %d channel days", len(rows))

    # Traffic sources per day
    rows = _report(
        yta, start, end,
        metrics="views,estimatedMinutesWatched",
        dimensions="day,insightTrafficSourceType", sort="day",
    )
    db.upsert(conn, "traffic_daily", [{
        "channel_id": channel_id,
        "day": r["day"],
        "source": r["insightTrafficSourceType"],
        "views": r["views"],
        "minutes_watched": r["estimatedMinutesWatched"],
    } for r in rows])

    # Per-video daily, for recently published videos only (one query each)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RECENT_VIDEO_DAYS)).isoformat()
    recent = [v for v in videos if v["published_at"] >= cutoff[:19]]
    total = 0
    for v in recent:
        v_start = max(start, date.fromisoformat(v["published_at"][:10]))
        try:
            rows = _report(
                yta, v_start, end,
                metrics=("views,estimatedMinutesWatched,averageViewDuration,"
                         "averageViewPercentage,likes,subscribersGained"),
                dimensions="day", filters=f"video=={v['video_id']}", sort="day",
            )
        except HttpError as e:
            log.warning("  video %s analytics failed: %s", v["video_id"], e)
            continue
        total += db.upsert(conn, "video_daily", [{
            "video_id": v["video_id"],
            "day": r["day"],
            "views": r["views"],
            "minutes_watched": r["estimatedMinutesWatched"],
            "avg_view_duration_s": r["averageViewDuration"],
            "avg_view_percentage": r["averageViewPercentage"],
            "likes": r["likes"],
            "subscribers_gained": r["subscribersGained"],
        } for r in rows])
        conn.commit()  # short write locks: the dashboard can read/write between videos
    log.info("  analytics: %d video-days across %d recent videos", total, len(recent))


# --------------------------------------------------------------------------
# Breakdowns: format split, subscribed vs not, top videos, search terms, cities
# --------------------------------------------------------------------------

def _safe(label: str, fn):
    """Run one breakdown query; log and skip it on API errors so the rest continue."""
    try:
        return fn()
    except HttpError as e:
        log.warning("  %s failed: %s", label, e)
        return None


def window_lists(yta, start: date, end: date, label: str = ""):
    """Top videos per format, top search terms and top cities for start..end.
    Returns (videos, search, cities); an item is None if its query failed."""
    vids = []
    for fmt in VIDEO_FORMATS:
        rows = _safe(f"top {fmt} ({label})", lambda: _report(
            yta, start, end,
            metrics=("views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
                     "subscribersGained,likes,comments,shares"),
            dimensions="video", filters=f"creatorContentType=={fmt}", sort="-views", maxResults=200))
        if rows is None:
            vids = None
            break
        vids += [{
            "video_id": r["video"], "content_type": fmt,
            "views": r["views"], "minutes_watched": r["estimatedMinutesWatched"],
            "avg_view_duration_s": r["averageViewDuration"],
            "avg_view_percentage": r["averageViewPercentage"],
            "subscribers_gained": r["subscribersGained"], "likes": r["likes"],
            "comments": r["comments"], "shares": r["shares"],
        } for r in rows]

    rows = _safe(f"search terms ({label})", lambda: _report(
        yta, start, end, metrics="views,estimatedMinutesWatched",
        dimensions="insightTrafficSourceDetail", filters="insightTrafficSourceType==YT_SEARCH",
        sort="-views", maxResults=25))
    search = None if rows is None else [{
        "key": r["insightTrafficSourceDetail"], "rank": i + 1,
        "views": r["views"], "minutes_watched": r["estimatedMinutesWatched"],
    } for i, r in enumerate(rows)]

    rows = _safe(f"cities ({label})", lambda: _report(
        yta, start, end, metrics="views,estimatedMinutesWatched",
        dimensions="city,country", sort="-views", maxResults=25))
    cities = None if rows is None else [{
        "key": r["city"], "extra": r["country"], "rank": i + 1,
        "views": r["views"], "minutes_watched": r["estimatedMinutesWatched"],
    } for i, r in enumerate(rows)]
    return vids, search, cities


def live_window_lists(channel_id: str, start: date, end: date):
    """Same as window_lists, fetched now for any date range (used by the dashboard's
    custom period). Nothing is stored."""
    creds = load_credentials(channel_id)
    yta = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
    return window_lists(yta, start, end, label=f"{start} to {end}")


def collect_breakdowns(yta, conn, channel_id: str, days: int) -> None:
    end = date.today()
    start = end - timedelta(days=days)

    # Daily: Shorts / regular videos / Live
    rows = _safe("format split", lambda: _report(
        yta, start, end, metrics="views,estimatedMinutesWatched,subscribersGained",
        dimensions="day,creatorContentType", sort="day"))
    if rows is not None:
        db.upsert(conn, "daily_breakdown", [{
            "channel_id": channel_id, "day": r["day"], "dim": "format", "key": r["creatorContentType"],
            "views": r["views"], "minutes_watched": r["estimatedMinutesWatched"],
            "subscribers_gained": r["subscribersGained"],
        } for r in rows])

    # Daily: subscribed vs not-subscribed viewers
    rows = _safe("subscribed split", lambda: _report(
        yta, start, end, metrics="views,estimatedMinutesWatched",
        dimensions="day,subscribedStatus", sort="day"))
    if rows is not None:
        db.upsert(conn, "daily_breakdown", [{
            "channel_id": channel_id, "day": r["day"], "dim": "subscribed", "key": r["subscribedStatus"],
            "views": r["views"], "minutes_watched": r["estimatedMinutesWatched"],
        } for r in rows])

    # Rolling windows: top videos per format, search terms, cities
    video_types = {}
    for w in WINDOWS:
        vids, search, cities = window_lists(yta, end - timedelta(days=w), end, label=f"{w}d")
        if vids is not None:  # only replace the stored list when every format query succeeded
            for v in vids:
                video_types[v["video_id"]] = v["content_type"]
            db.replace_rows(conn, "video_window", {"channel_id": channel_id, "window_days": w},
                            [{"channel_id": channel_id, "window_days": w, **v} for v in vids])
        conn.commit()
        if search is not None:
            db.replace_rows(conn, "window_list", {"channel_id": channel_id, "window_days": w, "dim": "search"},
                            [{"channel_id": channel_id, "window_days": w, "dim": "search", **r} for r in search])
        if cities is not None:
            db.replace_rows(conn, "window_list", {"channel_id": channel_id, "window_days": w, "dim": "city"},
                            [{"channel_id": channel_id, "window_days": w, "dim": "city", **r} for r in cities])

    # Remember each video's format (Short / Live / regular)
    conn.executemany("UPDATE videos SET content_type=? WHERE video_id=?",
                     [(t, v) for v, t in video_types.items()])
    log.info("  breakdowns: formats, audience, %d videos ranked, search terms, cities", len(video_types))


def _has_views(conn, channel_id: str) -> bool:
    row = conn.execute("SELECT COALESCE(SUM(views), 0) FROM channel_daily WHERE channel_id=? "
                       "AND day >= date('now', '-365 days')", (channel_id,)).fetchone()
    return row[0] > 0


# --------------------------------------------------------------------------

def collect_channel(channel_id: str, days: int = DEFAULT_LOOKBACK_DAYS,
                    breakdowns_only: bool = False) -> None:
    creds = load_credentials(channel_id)
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    yta = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
    captured_at = _now_utc()
    with db.session() as conn:
        if breakdowns_only:
            if _has_views(conn, channel_id):
                collect_breakdowns(yta, conn, channel_id, days)
            else:
                log.info("  breakdowns: skipped (no views in the last year)")
            return
        videos = collect_public(yt, conn, channel_id, captured_at)
        conn.commit()  # keep public snapshot even if analytics fails
        collect_analytics(yta, conn, channel_id, videos, days)
        conn.commit()
        if _has_views(conn, channel_id):  # empty channels: skip the extra queries
            collect_breakdowns(yta, conn, channel_id, days)
        else:
            log.info("  breakdowns: skipped (no views in the last year)")


def collect_all(days: int = DEFAULT_LOOKBACK_DAYS, breakdowns_only: bool = False) -> int:
    """Collect every registered channel. Returns number of failures."""
    with db.session() as conn:
        channels = [dict(r) for r in conn.execute("SELECT channel_id, title FROM channels")]
    if not channels:
        log.warning("No channels yet. Run: python -m tracker add-channel")
        return 0
    failures = 0
    for ch in channels:
        log.info("Collecting %s (%s)", ch["title"], ch["channel_id"])
        try:
            collect_channel(ch["channel_id"], days, breakdowns_only)
        except Exception:
            failures += 1
            log.exception("  FAILED for %s", ch["channel_id"])
    return failures
