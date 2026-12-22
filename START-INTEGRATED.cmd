@echo off
setlocal DisableDelayedExpansion
if "%~1"=="" goto :usage
if not "%~2"=="" goto :usage
"%~dp0AGV.cmd" integrated --transit-folder "%~f1\."
exit /b %errorlevel%

:usage
echo Usage: START-INTEGRATED.cmd "path to fresh TeamServe session folder"
exit /b 2
