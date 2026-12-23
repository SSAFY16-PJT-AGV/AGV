@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
title AGV - Pi product counts and private preview
echo Keep the controller and its Pi tunnel open. Close any other Pi camera preview first.
".venv\Scripts\python.exe" -B -u -m server.tools.pi_camera --products --preview
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
