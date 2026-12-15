# YouTube Tracker (own channels)

Collects data for the YouTube channels you own into a local SQLite database and shows it in a Streamlit dashboard.

**What it tracks**
- **Every collect run:** subscriber count, total views and video count for each channel, plus views, likes and comments for every upload. These come from the YouTube Data API.
- **Daily, from the YouTube Analytics API:** views, watch time, average view duration, average % viewed, subscribers gained and lost, likes, comments, shares, and traffic sources.
- **Daily per video:** the same analytics for each video published in the last 60 days.
- **Daily thumbnail impressions and click-through rate**, per channel and per video, from the YouTube Reporting API.
- **Breakdowns** (skipped for channels with no views):
  - Daily views, watch time and subscribers gained by format (Shorts / Videos / Live).
  - Daily views from subscribers vs non-subscribers.
  - For the last 7, 28, 90 and 365 days: the top 200 videos per format with retention and subscribers gained, the top 25 YouTube search terms, and the top 25 cities.

**Dashboard views**
- **All channels:** network totals, a per-channel comparison table, views by format, net subscribers, and a trend chart.
- **Single channel**, in four tabs:
  - **Overview:** headline numbers and daily charts.
  - **Formats:** Shorts vs Videos vs Live.
  - **Videos:** best and weakest videos by retention and subscribers per 1,000 views, compared within the same format and length.
  - **Search & audience:** search terms, cities, and subscribers vs non-subscribers.

To fetch only the breakdowns without the slow per-video daily pull:
```powershell
.venv\Scripts\python.exe -m tracker collect --days 365 --breakdowns-only
```

## 1. Install Python (one time)
Install Python 3.11+ from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"** during setup. Alternatively:
```powershell
winget install Python.Python.3.12
```

Then, in this folder:
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 2. Google Cloud setup (one time)
1. Go to https://console.cloud.google.com/ and create a project, for example "YouTube Tracker".
2. Go to **APIs & Services â†’ Library** and enable:
   - **YouTube Data API v3**
   - **YouTube Analytics API**
   - **YouTube Reporting API** (for impressions and click-through rate)
3. Go to **APIs & Services â†’ OAuth consent screen** (called "Google Auth Platform" in newer consoles):
   - User type: **External**.
   - Fill in the app name and your email.
   - Under **Test users**, add every Google account that owns or manages one of your channels.
4. Go to **APIs & Services â†’ Credentials â†’ Create credentials â†’ OAuth client ID**:
   - Application type: **Desktop app**.
   - Download the JSON file and save it in this folder as **`client_secret.json`**.

> **Token expiry:** While the app is in *Testing* status, Google expires refresh tokens after **7 days**, so you would have to rerun `add-channel` every week. To avoid that, click **Publish app** (set it to *In production*) on the consent screen. For personal use you don't need Google's verification. You'll see an "unverified app" warning when signing in: click *Advanced â†’ Go to app*.

## 3. Add your channels
```powershell
python -m tracker add-channel
```
A browser window opens. Sign in with the Google account that **owns or manages the channel**, then allow access. If the channel is a brand account, Google shows a *"Choose an account or brand account"* screen; pick the channel's name there, not your personal profile. An account with no YouTube channel is rejected and nothing is saved. Repeat the command once for each channel.

```powershell
python -m tracker channels
```

## 4. Collect data
First run: backfill a year of analytics.
```powershell
python -m tracker collect --days 365
```
After that, a normal run re-pulls the last 30 days, because YouTube revises recent numbers:
```powershell
python -m tracker collect
```

### Impressions and click-through rate
These come only from the YouTube Reporting API's daily "reach" report. Set up the report job once per channel:
```powershell
python -m tracker setup-reports
```
Google usually starts producing reports within 1â€“2 days. After that, this command downloads new reports to `data\reports\` and loads impressions and CTR into the database:
```powershell
python -m tracker fetch-reports
```
`run_collect.bat` runs `fetch-reports` after `collect` automatically.

> **Check the CTR scale once:** open one CSV in `data\reports\` and look at the `video_thumbnail_impressions_ctr` column. If its values look like `0.048`, nothing needs changing. If they look like `4.8`, set `REACH_CTR_IS_FRACTION = False` in `tracker/config.py`, then run `python -m tracker fetch-reports --reload`.

### Run it automatically every day
```powershell
schtasks /Create /TN "YouTube Tracker" /TR "`"$PWD\run_collect.bat`"" /SC DAILY /ST 17:00
```
For hourly view snapshots, use `/SC HOURLY` instead. Logs go to `logs\tracker.log`.

## 5. Dashboard
```powershell
streamlit run dashboard.py
```
The dashboard opens at http://localhost:8501.

## Files
| Path | Purpose |
|---|---|
| `tracker/config.py` | Paths, OAuth scopes, lookback windows |
| `tracker/auth.py` | Google sign-in; saves one token per channel in `tokens/` |
| `tracker/collect.py` | Data API + Analytics API â†’ database |
| `tracker/reporting.py` | Reporting API reach report (impressions, CTR) â†’ database |
| `tracker/db.py` | SQLite schema (`data/tracker.db`) |
| `dashboard.py` | Streamlit dashboard |

**Keep `client_secret.json` and `tokens/` private.** They give read access to your channels. Both are listed in `.gitignore`.

## Notes and limits
- Analytics data arrives 1â€“3 days late, so the latest days fill in over the following runs.
- Quota: Data API usage is about 1 unit per 50 videos per run, far below the free 10,000/day. The Analytics API has its own separate quota.
- **Revenue metrics:** add the `yt-analytics-monetary.readonly` scope in `config.py` (commented out there), then rerun `add-channel`.
- **Impressions and click-through rate** aren't available from the Analytics API. They come from the Reporting API's reach report, so they start from the day the report job was created and fill in 1â€“2 days late.
