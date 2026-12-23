from contextlib import asynccontextmanager
import json
import math
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from server.mqtt_client import start_mqtt, stop_mqtt
from server.observation_access import require_local_observation_access
from server.sim_api import router as sim_router
from server.twin_websocket import router as twin_router
from server.control import router as control_router, vision_router
from server.live_api import router as live_router
from server.field_preview import router as preview_router
from server.integrated_station import configured_station, router as station_router
from server.field_console import router as field_console_router
from server.manual_transfer import router as transfer_router


def load_live_runtime():
    from server.live_runtime import load_live_runtime as load
    return load()


def load_sim_runtime():
    """Load explicitly configured isolated simulation; no connection occurs here."""
    config_path = os.environ.get('AGV_SIM_CONFIG')
    if not config_path:
        return None
    token = os.environ.get('AGV_SIM_API_TOKEN', '')
    if not (32 <= len(token) <= 512 and all(33 <= ord(c) <= 126 for c in token)):
        raise ValueError('simulation API token must be 32 to 512 printable ASCII characters')
    path = Path(config_path).resolve()
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError('simulation configuration is too large')
    def pairs(items):
        data = {}
        for key, value in items:
            if key in data:
                raise ValueError('duplicate simulation configuration field')
            data[key] = value
        return data
    config = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs)
    required = {'database', 'map_file', 'robots', 'mqtt_port', 'mqtt_client_id'}
    if (not isinstance(config, dict) or not required.issubset(config)
            or set(config) - required - {'field_simulation', 'command_observations', 'investigation_notes'}
            or type(config.get('field_simulation', False)) is not bool
            or type(config.get('command_observations', False)) is not bool
            or type(config.get('investigation_notes', False)) is not bool
            or (config.get('command_observations', False) and not config.get('field_simulation', False))):
        raise ValueError('invalid simulation configuration fields')
    for key in ('database', 'map_file'):
        if not isinstance(config[key], str) or not config[key].strip() or config[key] == ':memory:':
            raise ValueError('invalid simulation file path')
    db_path = (path.parent / config['database']).resolve()
    map_path = (path.parent / config['map_file']).resolve()
    map_raw = map_path.read_bytes()
    if len(map_raw) > 4 * 1024 * 1024:
        raise ValueError('simulation map is too large')
    map_data = json.loads(map_raw.decode('utf-8'), object_pairs_hook=pairs)
    from server.sim_runtime import SimRuntime
    options = {}
    if config.get('field_simulation', False):
        options['field_simulation'] = True
    if config.get('command_observations', False):
        options['command_observations'] = True
    if config.get('investigation_notes', False):
        options['investigation_notes'] = True
    runtime = SimRuntime(db_path, map_data, config['robots'], port=config['mqtt_port'],
                         client_id=config['mqtt_client_id'], **options)
    return runtime, token


def load_physical_runtime():
    """Explicit offline rehearsal only. Never wire real reports to the mock ledger."""
    if os.getenv('AGV_PHYSICAL_EXECUTE') != '1':
        return None
    if (os.getenv('AGV_SIM_CONFIG') or os.getenv('AGV_LIVE_CONFIG') or os.getenv('AGV_TRANSIT_FOLDER')
            or os.getenv('AGV_PHYSICAL_OBSERVE') == '1'):
        raise ValueError('isolated rehearsal cannot coexist with simulation or live observation')
    from server.physical_dispatch import PhysicalDispatch
    from server.physical_task_inbox import PhysicalTaskInbox
    from server.physical_task_store import PhysicalTaskStore
    return PhysicalDispatch(PhysicalTaskStore(PhysicalTaskInbox(':memory:')), enabled=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.physical_runtime = load_physical_runtime()
    mqtt_service = start_mqtt()
    app.state.mqtt_service = mqtt_service
    app.state.sim_runtime = None
    app.state.sim_api_token = None
    app.state.live_runtime = None
    app.state.field_station = None
    station = None
    sim_runtime = None
    live_runtime = None
    try:
        live_runtime = load_live_runtime()
        station = configured_station(live_runtime)
        if live_runtime is not None:
            if os.getenv('AGV_N02_CAMERA') == '1' and not live_runtime.robots:
                live_runtime.practice_camera = mqtt_service.vision_snapshot
            live_runtime.start()
            app.state.live_runtime = live_runtime
        if station is not None:
            station.start()
            app.state.field_station = station
        sim_config = load_sim_runtime()
        if sim_config is not None:
            sim_runtime, token = sim_config
            sim_runtime.start()
            app.state.sim_runtime = sim_runtime
            app.state.sim_api_token = token
        yield
    finally:
        app.state.field_station = None
        app.state.sim_runtime = None
        app.state.sim_api_token = None
        app.state.live_runtime = None
        try:
            if station is not None:
                station.close()
            if sim_runtime is not None:
                sim_runtime.stop()
        finally:
            try:
                if live_runtime is not None:
                    live_runtime.stop()
            finally:
                try:
                    if app.state.physical_runtime is not None:
                        app.state.physical_runtime.store.inbox.close()
                        app.state.physical_runtime = None
                finally:
                    stop_mqtt(mqtt_service)


app = FastAPI(title="스마트 마트 관제 서버", lifespan=lifespan)
app.include_router(sim_router)
app.include_router(twin_router)
app.include_router(field_console_router)
app.include_router(transfer_router)
app.include_router(control_router)
app.include_router(vision_router)
app.include_router(live_router)
app.include_router(preview_router)
app.include_router(station_router)


@app.get('/field/status')
def field_status(request: Request):
    require_local_observation_access(request)
    if os.getenv('AGV_FIELD_SESSION') != '1':
        raise HTTPException(status_code=404)
    from server.tools.field_status import status
    return JSONResponse(status(request.app.state), headers={'Cache-Control': 'no-store'})


@app.get("/robots/physical-observations")
def physical_observations(request: Request):
    """Receipt age and reported events only. Never a motion permission."""
    require_local_observation_access(request)
    return JSONResponse(content=request.app.state.mqtt_service.physical_observations(),
                        headers={"Cache-Control": "no-store"})


@app.get("/robots/physical-recovery")
def physical_recovery_observations(request: Request):
    """Read explicitly bound isolated claims without enabling physical motion."""
    require_local_observation_access(request)
    try:
        from server.physical_recovery_diagnostics import PhysicalRecoveryDiagnostics
        diagnostics = getattr(request.app.state, 'physical_recovery_diagnostics', None)
        if type(diagnostics) is not PhysicalRecoveryDiagnostics:
            raise ValueError('explicit isolated diagnostics unavailable')
        return JSONResponse(content=diagnostics.snapshot(), headers={"Cache-Control": "no-store"})
    except Exception:
        raise HTTPException(status_code=503, detail="Physical recovery observations unavailable",
                            headers={"Cache-Control": "no-store"}) from None


def robot_snapshot(state):
    data = state.mqtt_service.snapshot()
    station = getattr(state, 'field_station', None)
    if station is None:
        return data
    report = station.status_snapshot()
    link = report['robot']['link']
    fresh = report['broker'] and link == 'ONLINE'
    robots = dict(data['robots'])
    robots[station.base.split('/')[1]] = dict(
        state=report['last'] if fresh else None, state_received_live=fresh,
        connection_report='online' if report['broker'] and link != 'OFFLINE' else 'offline',
        connection_received_live=report['broker'] and report['last'] is not None)
    return dict(data, robots=robots)


@app.get("/robots")
def robot_observations(request: Request):
    """Return historical MQTT observations, never an authorization to move."""
    require_local_observation_access(request)
    try:
        data = robot_snapshot(request.app.state)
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
        data = robot_snapshot(request.app.state)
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
