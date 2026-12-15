"""OAuth sign-in and token storage. One token file per channel."""
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from .config import CLIENT_SECRET_FILE, SCOPES, TOKENS_DIR


def _token_path(channel_id: str) -> Path:
    return TOKENS_DIR / f"{channel_id}.json"


def _save(creds: Credentials, channel_id: str) -> None:
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    _token_path(channel_id).write_text(creds.to_json(), encoding="utf-8")


def sign_in_new_channel() -> tuple[Credentials, dict]:
    """Open the browser, let the user pick a Google account / brand channel,
    and return (credentials, channel resource)."""
    if not CLIENT_SECRET_FILE.exists():
        raise SystemExit(
            f"Missing {CLIENT_SECRET_FILE}. Download your OAuth client "
            "(Desktop app) JSON from Google Cloud Console - see README.md."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET_FILE), SCOPES)
    # 'select_account' lets you choose a different channel each time;
    # 'consent' guarantees a refresh token is issued.
    creds = flow.run_local_server(port=0, prompt="select_account consent")

    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    resp = yt.channels().list(part="snippet,contentDetails", mine=True).execute()
    items = resp.get("items", [])
    if not items:
        raise SystemExit(
            "The account/channel you picked has no YouTube channel, so nothing was saved.\n"
            "Run add-channel again and choose the Google account that owns the channel. "
            "If it is a brand channel, pick the channel's name on Google's "
            "'Choose an account or brand account' screen, not your personal profile.\n"
            "That account must also be listed under Test users on the OAuth consent "
            "screen while the app is in Testing."
        )
    channel = items[0]
    _save(creds, channel["id"])
    return creds, channel


def load_credentials(channel_id: str) -> Credentials:
    path = _token_path(channel_id)
    if not path.exists():
        raise FileNotFoundError(
            f"No token for {channel_id}. Run: python -m tracker add-channel"
        )
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            _save(creds, channel_id)
        else:
            raise PermissionError(
                f"Token for {channel_id} is invalid. Re-run add-channel for it."
            )
    return creds
