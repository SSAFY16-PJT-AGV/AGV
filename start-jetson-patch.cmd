@echo off
setlocal
title JETANK - Passive Patch
cd /d "%~dp0"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -m server.tools.jetson_patch %*
if errorlevel 1 pause
