@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
title AGV - Jetson 02 - ultrasonic
echo Jetson 02 - read-only USB ultrasonic sensor. Keep Pi and position windows open.
".venv\Scripts\python.exe" -B -u -m server.tools.jetson_esp32 --slot 02
if errorlevel 1 pause
