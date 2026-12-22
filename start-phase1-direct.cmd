@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -m server.tools.direct_control %* --config server/examples/live_camera_phase1.json
if errorlevel 1 pause
