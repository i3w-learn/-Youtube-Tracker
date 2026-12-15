@echo off
REM Double-click to open the YouTube Tracker dashboard in your browser.
REM Keep this window open while you use it; close it to stop the dashboard.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m streamlit run dashboard.py
