@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONHOME="
set "PYTHONPATH="
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto :ready
echo Preparing AGV with Python 3.12...
if defined AGV_PYTHON goto :explicit
py -3.12 -c "import sys" >nul 2>&1
if errorlevel 1 goto :fallback
py -3.12 -m venv .venv
if errorlevel 1 goto :failed
goto :ready

:fallback
set "AGV_PYTHON=python"
:explicit
"%AGV_PYTHON%" -c "import sys; sys.exit(sys.version_info[:2] != (3,12))" >nul 2>&1
if errorlevel 1 goto :missing
"%AGV_PYTHON%" -m venv .venv
if errorlevel 1 goto :failed

:ready
if /i "%~1"=="--setup-twin" goto :twin
"%PY%" -B -u -m server.tools.field_setup
if errorlevel 1 goto :failed
"%PY%" -B -u -m server.tools.field_session %*
if errorlevel 1 goto :failed
exit /b 0

:twin
"%PY%" -B -u -m server.tools.field_setup --setup-twin
if errorlevel 1 goto :failed
exit /b 0

:missing
echo Install 64-bit Python 3.12 or set AGV_PYTHON to its python.exe path.
:failed
echo AGV stopped. Check the message above.
if "%~1"=="" pause
exit /b 1
