from contextlib import asynccontextmanager
import math
import os

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from server.mqtt_client import start_mqtt, stop_mqtt
from server.observation_access import require_local_observation_access
from server.control import router as control_router, vision_router, FIELD_ONLY
from server.live_api import router as live_router
from server.field_preview import router as preview_router


def load_live_runtime():
    from server.live_runtime import load_live_runtime as load
    return load()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv('AGV_SIM_CONFIG') or os.getenv('AGV_LIVE_DEMO') == '1' or os.getenv('AGV_FIELD_DRILL') == '1':
        raise RuntimeError('이 서버는 실물 관제 전용입니다. 가상 실행 설정을 해제하세요.')
    mqtt_service = start_mqtt()
    app.state.mqtt_service = mqtt_service
    app.state.live_runtime = None
    live_runtime = None
    try:
        live_runtime = load_live_runtime()
        if live_runtime is not None:
            if os.getenv('AGV_N02_CAMERA') == '1' and not live_runtime.robots:
                live_runtime.practice_camera = mqtt_service.vision_snapshot
            live_runtime.start()
            app.state.live_runtime = live_runtime
        yield
    finally:
        app.state.live_runtime = None
        try:
            if live_runtime is not None:
                live_runtime.stop()
        finally:
            stop_mqtt(mqtt_service)


app = FastAPI(title="스마트 마트 관제 서버", lifespan=lifespan)
if FIELD_ONLY:
    # Field consoles never fall back to legacy, generated robot telemetry.
    from server.live_api import live_digital_twin
    app.add_api_websocket_route('/ws/digital-twin', live_digital_twin)
else:
    from server.twin_websocket import router as twin_router
    app.include_router(twin_router)
app.include_router(control_router)
app.include_router(vision_router)
app.include_router(live_router)
app.include_router(preview_router)


@app.get('/field/status')
def field_status(request: Request):
    require_local_observation_access(request)
    if os.getenv('AGV_FIELD_SESSION') != '1':
        raise HTTPException(status_code=404)
    from server.tools.field_status import status
    return JSONResponse(status(request.app.state), headers={'Cache-Control': 'no-store'})


@app.get("/robots/physical-recovery")
def physical_recovery_observations(request: Request):
    """Read explicitly bound isolated claims without enabling physical motion."""
    require_local_observation_access(request)
    try:
        diagnostics = getattr(request.app.state, 'physical_recovery_diagnostics', None)
        if diagnostics is None:
            raise ValueError('explicit isolated diagnostics unavailable')
        from server.physical_recovery_diagnostics import PhysicalRecoveryDiagnostics
        if type(diagnostics) is not PhysicalRecoveryDiagnostics:
            raise ValueError('explicit isolated diagnostics unavailable')
        return JSONResponse(content=diagnostics.snapshot(), headers={"Cache-Control": "no-store"})
    except Exception:
        raise HTTPException(status_code=503, detail="Physical recovery observations unavailable",
                            headers={"Cache-Control": "no-store"}) from None


@app.get("/robots")
def robot_observations(request: Request):
    """Return historical MQTT observations, never an authorization to move."""
    require_local_observation_access(request)
    try:
        service = request.app.state.mqtt_service
        data = service.snapshot()
        if (not isinstance(data, dict)
                or type(data.get("connected")) is not bool
                or type(data.get("ready")) is not bool
                or not isinstance(data.get("robots"), dict)
                or (data["ready"] and not data["connected"])):
            raise ValueError("invalid observation snapshot")
        result = {key: data[key] for key in ("connected", "ready", "robots")}
        return JSONResponse(content=result, headers={"Cache-Control": "no-store"})
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="MQTT observations unavailable",
            headers={"Cache-Control": "no-store"},
        ) from None


@app.get("/robots/battery")
def robot_battery_observations(request: Request):
    """Summarize reported battery data without treating it as live evidence."""
    require_local_observation_access(request)
    try:
        data = request.app.state.mqtt_service.snapshot()
        if (not isinstance(data, dict)
                or type(data.get("connected")) is not bool
                or type(data.get("ready")) is not bool
                or not isinstance(data.get("robots"), dict)
                or (data["ready"] and not data["connected"])):
            raise ValueError("invalid observation snapshot")
        robots = {}
        for robot_id, observation in data["robots"].items():
            if (not isinstance(robot_id, str) or not isinstance(observation, dict)
                    or type(observation.get("state_received_live")) is not bool
                    or type(observation.get("connection_received_live")) is not bool
                    or observation.get("connection_report") not in (None, "online", "offline")):
                raise ValueError("invalid robot observation")
            state = observation.get("state")
            if state is None:
                status, value = "no_state", None
            elif not isinstance(state, dict):
                raise ValueError("invalid robot state")
            elif "battery" not in state:
                status, value = "not_reported", None
            elif state["battery"] is None:
                status, value = "unknown", None
            elif (type(state["battery"]) is int
                  or (type(state["battery"]) is float and math.isfinite(state["battery"]))):
                status, value = "reported", state["battery"]
            else:
                status, value = "invalid", None
            robots[robot_id] = {"status": status, "value": value,
                                "ratio_range": 0 <= value <= 1 if status == "reported" else None,
                                "state_received_live": observation["state_received_live"],
                                "connection_report": observation["connection_report"],
                                "connection_received_live": observation["connection_received_live"]}
        return JSONResponse(content={"connected": data["connected"], "ready": data["ready"],
                                     "robots": robots}, headers={"Cache-Control": "no-store"})
    except Exception:
        raise HTTPException(status_code=503, detail="MQTT observations unavailable",
                            headers={"Cache-Control": "no-store"}) from None


@app.get("/robots/diagnostics")
def robot_observation_diagnostics(request: Request):
    """Report local receive timing, not physical status or permission."""
    require_local_observation_access(request)
    try:
        result = request.app.state.mqtt_service.observation_diagnostics()
        return JSONResponse(content=result, headers={"Cache-Control": "no-store"})
    except Exception:
        raise HTTPException(status_code=503, detail="MQTT observations unavailable",
                            headers={"Cache-Control": "no-store"}) from None
