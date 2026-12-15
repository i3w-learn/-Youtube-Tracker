"""Paths and settings. Override any path with an environment variable if needed."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CLIENT_SECRET_FILE = Path(os.environ.get("YT_CLIENT_SECRET", ROOT / "client_secret.json"))
TOKENS_DIR = Path(os.environ.get("YT_TOKENS_DIR", ROOT / "tokens"))
DB_PATH = Path(os.environ.get("YT_DB_PATH", ROOT / "data" / "tracker.db"))
REPORTS_DIR = Path(os.environ.get("YT_REPORTS_DIR", ROOT / "data" / "reports"))

# Rolling windows (days) for top-video, search-term and city lists.
# They match the dashboard's period choices.
WINDOWS = (7, 28, 90, 365)

# Formats YouTube reports (creatorContentType filter values) used for per-video lists.
VIDEO_FORMATS = ("videoOnDemand", "shorts", "liveStream")

# Scale of video_thumbnail_impressions_ctr in the Reporting API reach CSVs.
# True = fraction (0.048 means 4.8%). Not yet confirmed against real data:
# open a CSV in data/reports; if CTR values look like 4.8 rather than 0.048,
# set this to False and run:  python -m tracker fetch-reports --reload
REACH_CTR_IS_FRACTION = True

# Read-only access to the channel and its analytics.
SCOPES = [
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
# Add this scope too if you want revenue metrics (monetized channels only):
#   "https://www.googleapis.com/auth/yt-analytics-monetary.readonly"

# Each collect run re-pulls this many days of analytics, because YouTube
# reports with a 1-3 day delay and revises recent numbers.
DEFAULT_LOOKBACK_DAYS = 30

# Per-video daily analytics are pulled only for videos published within
# this many days (older videos still get daily public-stat snapshots).
RECENT_VIDEO_DAYS = 60
