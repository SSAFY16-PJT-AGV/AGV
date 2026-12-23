@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONHOME="
set "PYTHONPATH="
title AGV - Pi MQTT and Unreal - risk 02
call start-live-unreal.cmd --mode pi --risk-slot 02
exit /b %errorlevel%
