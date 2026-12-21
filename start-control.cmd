@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
echo http://127.0.0.1:8787/control/
".venv\Scripts\python.exe" -m server.tools.order_demo --map maps/twin/warehouse_01.json --synthetic --http-port 8787 --state-dir ".venv\demo-%RANDOM%-%RANDOM%"
if errorlevel 1 pause
