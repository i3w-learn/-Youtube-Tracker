@echo off
REM Used by Windows Task Scheduler to collect data daily.
cd /d "%~dp0"
set PY=python
if exist ".venv\Scripts\python.exe" set PY=.venv\Scripts\python.exe

"%PY%" -m tracker collect
set COLLECT_RC=%ERRORLEVEL%

REM Impressions / CTR from the Reporting API (needs: python -m tracker setup-reports, once)
"%PY%" -m tracker fetch-reports
set REPORTS_RC=%ERRORLEVEL%

if not %COLLECT_RC%==0 exit /b %COLLECT_RC%
exit /b %REPORTS_RC%
