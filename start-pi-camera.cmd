@echo off
setlocal
title N02 Pi Camera
cd /d "%~dp0"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -m server.tools.pi_camera
if errorlevel 1 pause
