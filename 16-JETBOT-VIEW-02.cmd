@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONHOME="
set "PYTHONPATH="
title AGV - 16 Jetbot 02 - floor camera preview
echo Jetbot 02 - read-only camera. Close this preview before any driving session.
".venv\Scripts\python.exe" -B -u -m field02.jetbot_preview
if errorlevel 1 pause
