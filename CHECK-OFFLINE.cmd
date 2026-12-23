@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONUTF8=1"
set "PYTHON_DOTENV_DISABLED=1"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Missing Python environment. See FIELD-02.md.
    exit /b 1
)
echo Offline checks. No hardware, SSH, MQTT broker or game launch.
"%PY%" -B -m unittest ^
 server.tests.test_integrated_station server.tests.test_integrated_launcher ^
 server.tests.test_v3_integration_contract server.tests.test_field_order_contract_integration ^
 server.tests.test_live_risk server.tests.test_physical_risk server.tests.test_session_sensor ^
 server.tests.test_live_unreal_launch server.tests.test_pi_control server.tests.test_jetson_patch ^
 server.tests.test_transit_identity server.tests.test_pi_preview server.tests.test_pi_camera ^
 vision.test_n02_camera vision.test_shelf_inventory agv.tests.test_drive_02 agv.tests.test_benchgrip_live ^
 server.tests.test_map_tracking server.tests.test_mqtt_client server.tests.test_n02_vision ^
 agv.tests.test_merged_navigation agv.tests.test_benchgrip agv.tests.test_onboard_command_cycle ^
 agv.tests.test_onboard_grip_route agv.tests.test_onboard_servo_stages agv.tests.test_executor_arm_timeout
if errorlevel 1 exit /b 1
"%PY%" -B -m agv.tools.benchgrip grip --robot physical-2 --dry-run
exit /b %errorlevel%
