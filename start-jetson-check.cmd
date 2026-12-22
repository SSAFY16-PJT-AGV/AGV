@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" goto :setup
if not exist ".venv\broker-deps\amqtt\broker.py" goto :setup
if not exist ".venv\jetson-check-deps\paho\mqtt\client.py" goto :setup
".venv\Scripts\python.exe" -B -m server.tools.jetson_order_check %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %RC%
:setup
echo Run setup-live-twin.cmd or follow server\docs\jetson_order_check.md for Python-only setup.
pause
exit /b 1
