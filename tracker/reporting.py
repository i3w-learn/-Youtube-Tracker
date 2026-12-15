"""YouTube Reporting API: thumbnail impressions and click-through rate.

The Analytics API (collect.py) has no thumbnail-impression metrics; they are
only in the Reporting API's "reach" report (channel_reach_basic_*). Google
generates that report once a day as a CSV; we download it and load the
numbers into channel_daily / video_daily (impressions, ctr in percent).

Usage:
    python -m tracker setup-reports            # create the reporting job (one-time)
    python -m tracker fetch-reports            # download + load new reports
    python -m tracker fetch-reports --reload   # re-load every saved CSV
"""
import csv
import io
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from google.auth.transport.requests import AuthorizedSession
from googleapiclient.discovery import build

from . import db
from .auth import load_credentials
from .config import REACH_CTR_IS_FRACTION, REPORTS_DIR

log = logging.getLogger("tracker")

REACH_PREFIX = "channel_reach_basic"


def _reporting_service(channel_id):
    creds = load_credentials(channel_id)
    svc = build("youtubereporting", "v1", credentials=creds, cache_discovery=False)
    return svc, creds


def _is_reach(report_type_id: str) -> bool:
    return report_type_id.startswith(REACH_PREFIX)


# --------------------------------------------------------------------------
# Job setup
# --------------------------------------------------------------------------

def setup_jobs(channel_id: str) -> str | None:
    """Make sure a reach-report job exists for the channel. Returns its job ID."""
    svc, _ = _reporting_service(channel_id)

    existing = [j for j in svc.jobs().list().execute().get("jobs", []) if _is_reach(j["reportTypeId"])]
    if existing:
        log.info("  Reach job already exists: %s (%s)", existing[0]["id"], existing[0]["reportTypeId"])
        return existing[0]["id"]

    available = sorted(
        rt["id"] for rt in svc.reportTypes().list().execute().get("reportTypes", [])
        if _is_reach(rt["id"])
    )
    if not available:
        log.warning("  No %s* report type is available for this channel", REACH_PREFIX)
        return None
    report_type = available[-1]  # newest version, e.g. channel_reach_basic_a1

    job = svc.jobs().create(body={
        "reportTypeId": report_type,
        "name": f"InbuiltTracker {report_type}",
    }).execute()
    with db.session() as conn:
        db.upsert(conn, "reporting_jobs", [{
            "job_id": job["id"],
            "channel_id": channel_id,
            "report_type_id": report_type,
            "name": job.get("name", ""),
        }])
    log.info("  Created job %s for %s. First reports usually appear within 1-2 days.",
             job["id"], report_type)
    return job["id"]


# --------------------------------------------------------------------------
# CSV -> database
# --------------------------------------------------------------------------

def _iso_day(d: str) -> str:
    d = d.strip()
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d


def load_reach_csv(conn, text: str) -> tuple[int, int]:
    """Aggregate a reach-report CSV into per-day impressions and CTR.

    The CSV is broken down by video, country, subscribed status, etc., so we
    sum impressions and impression-weighted clicks per (video, day) and per
    (channel, day). CTR is stored as a percentage (e.g. 4.8 = 4.8%).
    Returns (video_day_rows, channel_day_rows).
    """
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "video_thumbnail_impressions" not in reader.fieldnames:
        return 0, 0

    per_video = defaultdict(lambda: [0.0, 0.0])    # (video_id, day) -> [impressions, clicks]
    per_channel = defaultdict(lambda: [0.0, 0.0])  # (channel_id, day) -> [impressions, clicks]
    for row in reader:
        imp = float(row.get("video_thumbnail_impressions") or 0)
        ctr = float(row.get("video_thumbnail_impressions_ctr") or 0)
        if not REACH_CTR_IS_FRACTION:
            ctr /= 100
        clicks = imp * ctr
        day = _iso_day(row["date"])
        for acc in (per_video[(row["video_id"], day)], per_channel[(row["channel_id"], day)]):
            acc[0] += imp
            acc[1] += clicks

    def ctr_pct(imp, clicks):
        return round(clicks / imp * 100, 4) if imp else None

    n_v = db.upsert(conn, "video_daily", [
        {"video_id": vid, "day": day, "impressions": int(imp), "ctr": ctr_pct(imp, clicks)}
        for (vid, day), (imp, clicks) in per_video.items()
    ])
    n_c = db.upsert(conn, "channel_daily", [
        {"channel_id": ch, "day": day, "impressions": int(imp), "ctr": ctr_pct(imp, clicks)}
        for (ch, day), (imp, clicks) in per_channel.items()
    ])
    return n_v, n_c


# --------------------------------------------------------------------------
# Download
# --------------------------------------------------------------------------

def fetch_reports(channel_id: str, since_days: int = 30) -> int:
    """Download and load new reach reports for a channel. Returns count."""
    svc, creds = _reporting_service(channel_id)
    session = AuthorizedSession(creds)
    since = (datetime.now(timezone.utc) - timedelta(days=since_days)).strftime(
        "%Y-%m-%dT00:00:00.000000Z"
    )

    with db.session() as conn:
        downloaded = {r["report_id"] for r in conn.execute("SELECT report_id FROM report_downloads")}

    jobs = [j for j in svc.jobs().list().execute().get("jobs", []) if _is_reach(j["reportTypeId"])]
    if not jobs:
        log.warning("  No reach reporting job found. Run: python -m tracker setup-reports")
        return 0

    total = 0
    for job in jobs:
        reports, page = [], None
        while True:
            r = svc.jobs().reports().list(jobId=job["id"], createdAfter=since, pageToken=page).execute()
            reports += r.get("reports", [])
            page = r.get("nextPageToken")
            if not page:
                break
        # Oldest first, so a later (backfill) report for the same day wins.
        reports.sort(key=lambda rep: rep.get("createTime", ""))

        for report in reports:
            rid = report["id"]
            if rid in downloaded:
                continue
            resp = session.get(report["downloadUrl"])
            if resp.status_code != 200:
                log.warning("  Failed to download report %s: HTTP %s", rid, resp.status_code)
                continue

            REPORTS_DIR.mkdir(parents=True, exist_ok=True)
            (REPORTS_DIR / f"{rid}.csv").write_text(resp.text, encoding="utf-8")

            with db.session() as conn:
                n_v, n_c = load_reach_csv(conn, resp.text)
                db.upsert(conn, "report_downloads", [{
                    "report_id": rid,
                    "job_id": job["id"],
                    "start_time": report.get("startTime", ""),
                    "end_time": report.get("endTime", ""),
                }])
            total += 1
            log.info("  Loaded report %s (%s): %d video-days, %d channel-days",
                     rid, report.get("startTime", "?")[:10], n_v, n_c)
    return total


def reload_saved_reports() -> int:
    """Re-load every CSV in data/reports (e.g. after changing REACH_CTR_IS_FRACTION)."""
    with db.session() as conn:
        order = {r["report_id"]: r["start_time"] or "" for r in conn.execute(
            "SELECT report_id, start_time FROM report_downloads")}
    files = sorted(REPORTS_DIR.glob("*.csv"), key=lambda p: order.get(p.stem, ""))
    with db.session() as conn:
        for f in files:
            load_reach_csv(conn, f.read_text(encoding="utf-8"))
    log.info("Re-loaded %d saved report files", len(files))
    return len(files)


# --------------------------------------------------------------------------

def _channels():
    with db.session() as conn:
        return [dict(r) for r in conn.execute("SELECT channel_id, title FROM channels")]


def setup_all_jobs() -> None:
    channels = _channels()
    if not channels:
        log.warning("No channels yet. Run: python -m tracker add-channel")
    for ch in channels:
        log.info("Setting up reporting job for %s (%s)", ch["title"], ch["channel_id"])
        setup_jobs(ch["channel_id"])


def fetch_all_reports() -> int:
    """Returns number of channels that failed."""
    channels = _channels()
    if not channels:
        log.warning("No channels yet. Run: python -m tracker add-channel")
        return 0
    total, failures = 0, 0
    for ch in channels:
        log.info("Fetching reports for %s (%s)", ch["title"], ch["channel_id"])
        try:
            total += fetch_reports(ch["channel_id"])
        except Exception:
            failures += 1
            log.exception("  FAILED for %s", ch["channel_id"])
    log.info("Loaded %d new reports total", total)
    return failures
