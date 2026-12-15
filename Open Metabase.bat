@echo off
REM Double-click to start the Metabase copy of the dashboard (http://localhost:3000).
REM Keep this window open while you use it; close it to stop Metabase. Starting takes about a minute.
start "" cmd /c "timeout /t 60 >nul & start http://localhost:3000"
call "%~dp0metabase\run.bat"
