@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -m server.tools.live_continuous_demo --web-port 8788 --start-delay 20 %*
if errorlevel 1 pause
