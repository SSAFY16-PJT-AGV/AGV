@echo off
setlocal DisableDelayedExpansion
call "%~dp0AGV.cmd" live
if errorlevel 1 pause
