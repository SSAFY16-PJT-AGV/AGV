@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "AGV_LIVE_CONFIG=server/examples/live_camera_phase1.json"
".venv\Scripts\python.exe" -m server.tools.pi_control --live
if errorlevel 1 pause
