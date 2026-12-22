@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if not defined AGV_UE_ROOT set "AGV_UE_ROOT=C:\Program Files\Epic Games\UE_5.7"
set "BUILD=%AGV_UE_ROOT%\Engine\Build\BatchFiles\Build.bat"
set "TWIN=%~dp0..\AGV-Twin"
if not exist "%BUILD%" (
    echo Unreal Engine 5.7 was not found. Set AGV_UE_ROOT to the installed UE_5.7 folder.
    goto :failure
)
if not exist "%TWIN%\agvSimulation.uproject" (
    echo Put feature/live-inventory-twin in AGV-Twin next to AGV-Server.
    goto :failure
)
if not exist "%TWIN%\Source\agvSimulation\Private\AGVLocalEndpoint.h" (
    echo Wrong Unreal version. Use feature/live-inventory-twin.
    goto :failure
)
if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv
    if errorlevel 1 goto :failure
)
set "PY=.venv\Scripts\python.exe"
"%PY%" -B -m server.tools.check_twin_assets "%TWIN%"
if errorlevel 1 goto :failure
"%PY%" -m pip install -r server\requirements.txt numpy==2.5.5 opencv-python-headless==4.10.0.84
if errorlevel 1 goto :failure
"%PY%" -m pip install --upgrade --target .venv\broker-deps amqtt==0.11.3
if errorlevel 1 goto :failure
"%PY%" -m pip install --upgrade --no-deps --target .venv\jetson-check-deps paho-mqtt==1.6.1
if errorlevel 1 goto :failure
call "%BUILD%" agvSimulationEditor Win64 Development -Project="%TWIN%\agvSimulation.uproject" -WaitMutex
if errorlevel 1 goto :failure
echo Setup completed. Start the MQTT demo with start-live-unreal.cmd --mode demo.
exit /b 0
:failure
echo Setup failed. Check Python 3.12, UE 5.7, C++ tools and the error above.
pause
exit /b 1
