"""Local real-state dashboard and digital-twin projection for the live runtime."""
import asyncio
import secrets
import os
import re
import time

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from server.field_projection import field_view, live_snapshot
from server.live_inventory import PlanConflict
from server.live_risk import LiveRisk
from server.live_twin import LiveTwinGap, TrackingProjection
from server.observation_access import require_local_observation_access
from server.operation_log_api import create_log_router


router = APIRouter()
_TWIN_TOKEN = re.compile(r'[A-Za-z0-9_-]{32,128}\Z', re.ASCII)


class InventoryPlan(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    revision: int
    initial: dict[str, list[int]]
    targets: dict[str, int]
    customer: dict[str, bool]


def _runtime(request):
    require_local_observation_access(request)
    runtime = getattr(request.app.state, 'live_runtime', None)
    if runtime is None:
        raise HTTPException(503, 'Live inventory runtime unavailable')
    return runtime


router.include_router(create_log_router(_runtime))


@router.get('/live/status')
def status(request: Request):
    runtime = _runtime(request)
    station = getattr(request.app.state, 'field_station', None)
    field = field_view(station) if station is not None else None
    return JSONResponse(live_snapshot(runtime, field), headers={'Cache-Control': 'no-store'})


@router.put('/live/plan')
def update_plan(request: Request, plan: InventoryPlan):
    runtime = _runtime(request)
    if len(request.headers.getlist('origin')) != 1:
        raise HTTPException(403, 'Same-origin request required')
    try:
        saved = runtime.configure_plan(**plan.model_dump())
    except PlanConflict as exc:
        raise HTTPException(409, '수량이 변경됐거나 작업 중입니다. 관제 상태를 다시 확인하세요.') from exc
    except ValueError as exc:
        raise HTTPException(422, '품목별 네 줄의 재고와 보충 목표를 확인하세요.') from exc
    return JSONResponse(saved, headers={'Cache-Control': 'no-store'})


async def stream_live_twin(websocket, runtime):
    if runtime is None:
        await websocket.close(code=1008)
        return
    # The shared observer policy validates the direct peer, local Host and
    # optional bearer token. Native clients may have no Origin. When an Origin
    # is present, also require the explicitly configured Unreal token.
    scope = dict(websocket.scope, type='http', scheme='http',
                 headers=[(name, value) for name, value in websocket.scope['headers'] if name.lower() != b'origin'])
    try:
        require_local_observation_access(Request(scope))
    except HTTPException:
        await websocket.close(code=1008)
        return
    origins = websocket.headers.getlist('origin')
    if origins:
        configured = os.environ.get('AGV_TWIN_UNREAL_TOKEN', '')
        supplied = websocket.headers.getlist('x-agv-twin-token')
        # UE implementations may include the listener port in their loopback
        # Origin. Permit the validated local Host or a literal loopback Origin,
        # with the same token requirement; cross-origin browsers remain denied.
        local_origins = {'http://127.0.0.1', 'http://[::1]',
                         'http://' + websocket.headers.getlist('host')[0].lower()}
        if (len(origins) != 1 or origins[0] not in local_origins or len(supplied) != 1
                or _TWIN_TOKEN.fullmatch(configured) is None or _TWIN_TOKEN.fullmatch(supplied[0]) is None
                or not secrets.compare_digest(configured, supplied[0])):
            await websocket.close(code=1008)
            return
    if not hasattr(websocket.app.state, 'twin_peers'):
        websocket.app.state.twin_peers = set()
    peers = websocket.app.state.twin_peers
    # Use the same validated snapshot as the controller UI. Never override
    # registered robot telemetry, simulation sessions or dispatch-enabled runs.
    tracking = None
    station = getattr(websocket.app.state, 'field_station', None)
    if ((station is not None or os.getenv('AGV_PASSIVE_PATCH') == '1')
            and getattr(runtime, 'robots', None) == {}
            and not runtime.twin.mapping and runtime.dispatch_enabled is False
            and runtime.operation_logs.source == 'live'
            and (station is not None or runtime.practice_camera)):
        tracking = TrackingProjection()
    await websocket.accept()
    risk = LiveRisk(runtime, getattr(websocket.app.state, 'mqtt_service', None), tracking,
                    supervised=station is not None)
    peers.add(id(websocket))
    revision = None
    try:
        while True:
            try:
                revision, messages = runtime.twin.events_since(revision)
            except LiveTwinGap:
                await websocket.close(code=1012)
                return
            for message in messages:
                await websocket.send_json(message)
            camera = None
            if tracking is not None:
                if station is not None:
                    camera = field_view(station)['tracking']
                else:
                    camera = (runtime.practice_camera() or {}).get('tracking')
                for message in tracking.update(camera, time.time()):
                    await websocket.send_json(message)
                    console = getattr(websocket.app.state, 'field_console', None)
                    if console is not None:
                        try:
                            console.bridge.delivered(message)
                        except OSError:
                            # A journal error must never interrupt the supervision channel.
                            pass
            overlay = risk.update(camera)
            if overlay:
                await websocket.send_json(overlay)
            try:
                event = await asyncio.wait_for(websocket.receive(), timeout=0.1)
                if event['type'] == 'websocket.disconnect':
                    return
                # No client message authorizes physical work or changes stock.
            except asyncio.TimeoutError:
                pass
    except WebSocketDisconnect:
        pass
    finally:
        peers.discard(id(websocket))


@router.websocket('/ws/live-digital-twin')
async def live_digital_twin(websocket: WebSocket):
    await stream_live_twin(websocket, getattr(websocket.app.state, 'live_runtime', None))
