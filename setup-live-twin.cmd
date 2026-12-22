@echo off
setlocal DisableDelayedExpansion
call "%~dp0AGV.cmd" --setup-twin
if not errorlevel 1 exit /b 0
pause
exit /b 1
