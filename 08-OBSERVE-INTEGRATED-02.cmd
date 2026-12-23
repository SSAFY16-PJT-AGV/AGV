@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONHOME="
set "PYTHONPATH="
title AGV - 08 Jetson 02 - integrated camera
echo Close other Jetson camera apps before use. Only camera and tilt readback. No driving or arm commands.
".venv\Scripts\python.exe" -B -u -m server.tools.jetson_patch --slot 02 --integrated-02
if errorlevel 1 pause
