@echo off
setlocal
title N02 Pi Camera Setup
cd /d "%~dp0"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" -m server.tools.pi_camera --setup
if errorlevel 1 pause
