"""Command line entry point.

    python -m tracker add-channel          sign in and register a channel
    python -m tracker channels             list registered channels
    python -m tracker collect [--days N]   pull latest data for all channels
"""
import argparse
import logging
import sys

from . import db
from .config import DEFAULT_LOOKBACK_DAYS, ROOT


def main() -> int:
    p = argparse.ArgumentParser(prog="tracker")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add-channel", help="Sign in with Google and register a channel")
    sub.add_parser("channels", help="List registered channels")
    c = sub.add_parser("collect", help="Collect data for all channels")
    c.add_argument("--days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                   help=f"Days of analytics to (re)pull (default {DEFAULT_LOOKBACK_DAYS}; "
                        "use e.g. 365 for a first backfill)")
    c.add_argument("--breakdowns-only", action="store_true",
                   help="Only fetch format/audience/top-video/search/city data (skips the slow per-video daily pull)")
    sub.add_parser("daily", help="Daily job: collect + fetch-reports (used by the scheduled task)")
    sub.add_parser("competitors", help="Snapshot competitor channels' public numbers (also part of daily)")
    sub.add_parser("setup-reports", help="Create the Reporting API job for impressions/CTR (one-time)")
    f = sub.add_parser("fetch-reports", help="Download new impressions/CTR reports and load them")
    f.add_argument("--reload", action="store_true",
                   help="Re-load all saved CSVs in data/reports instead of downloading")
    args = p.parse_args()

    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(log_dir / "tracker.log", encoding="utf-8")],
    )

    if args.cmd == "add-channel":
        from .auth import sign_in_new_channel
        _, ch = sign_in_new_channel()
        with db.session() as conn:
            db.upsert(conn, "channels", [{
                "channel_id": ch["id"],
                "title": ch["snippet"]["title"],
                "uploads_playlist": ch["contentDetails"]["relatedPlaylists"]["uploads"],
            }])
        print(f"Added channel: {ch['snippet']['title']} ({ch['id']})")
        print("Next: python -m tracker collect --days 365")
        return 0

    if args.cmd == "channels":
        with db.session() as conn:
            rows = conn.execute("SELECT channel_id, title, added_at FROM channels").fetchall()
        if not rows:
            print("No channels registered.")
        for r in rows:
            print(f"{r['channel_id']}  {r['title']}  (added {r['added_at']})")
        return 0

    if args.cmd == "collect":
        from .collect import collect_all
        return 1 if collect_all(args.days, args.breakdowns_only) else 0

    if args.cmd == "daily":
        from .collect import collect_all
        from .reporting import fetch_all_reports
        logging.getLogger("tracker").info("=== Daily run started ===")
        failed = collect_all(DEFAULT_LOOKBACK_DAYS)
        try:
            failed += fetch_all_reports()
        except Exception:
            logging.getLogger("tracker").exception("fetch-reports failed")
            failed += 1
        try:  # competitors' public numbers (Competitors page)
            from .competitors import collect as collect_competitors
            failed += collect_competitors()
        except Exception:
            logging.getLogger("tracker").exception("competitors failed")
            failed += 1
        try:  # report columns + excluded channels as a table, for Metabase
            from .report import sync_groups_table
            sync_groups_table()
        except Exception:
            logging.getLogger("tracker").exception("sync_groups_table failed")
        logging.getLogger("tracker").info("=== Daily run finished (%d failures) ===", failed)
        return 1 if failed else 0

    if args.cmd == "competitors":
        from .competitors import collect as collect_competitors
        return 1 if collect_competitors() else 0

    if args.cmd == "setup-reports":
        from .reporting import setup_all_jobs
        setup_all_jobs()
        return 0

    if args.cmd == "fetch-reports":
        from .reporting import fetch_all_reports, reload_saved_reports
        if args.reload:
            reload_saved_reports()
            return 0
        return 1 if fetch_all_reports() else 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
