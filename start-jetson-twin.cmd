@echo off
setlocal
title JETANK - Unreal observation
cd /d "%~dp0"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -m server.tools.jetson_twin %*
if errorlevel 1 pause
