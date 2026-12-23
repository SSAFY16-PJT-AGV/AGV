"""Local read-only view of MQTT observations and the Unreal bridge."""
import asyncio
import json
import os
import re
import stat
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from server.field_projection import field_view, live_snapshot
from server.live_inventory import LAYOUT, PRODUCT_SHELVES, SHIPPING_SLOTS
from server.live_mqtt import _json as _mqtt_json
from server.observation_access import require_local_observation_access
from server.twin_websocket import MAX_OBSERVATION_AGE_SECONDS, _message, _robot_mapping

router = APIRouter(prefix='/control')
vision_router = APIRouter()
BASE = Path(__file__).resolve().parent
PROTECTED = [Depends(require_local_observation_access)]
HEADERS = {'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY'}


def _jetson_check(path):
    """Read the SSH checker's last snapshot only. Receipts are not robot state or work results."""
    try:
        if not path.is_absolute() or path.drive.startswith('\\\\') or not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError
        with path.open('rb') as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError
        report = _mqtt_json(raw)
        counts = {'waiting': (0,), 'connected': (0, 1), 'received': (2,), 'failed': (0, 1, 2)}
        if (set(report) != {'status', 'timestamp', 'robot', 'session', 'receipts'}
                or report['robot'] != 'AGV_01' or not isinstance(report['session'], str)
                or not re.fullmatch(r'[0-9a-fA-F]{32}', report['session'])
                or type(report['timestamp']) is not float or not 0 < report['timestamp'] <= time.time() + 5
                or not isinstance(report['status'], str) or not isinstance(report['receipts'], list)
                or len(report['receipts']) not in counts.get(report['status'], ())):
            raise ValueError
        for index, row in enumerate(report['receipts']):
            if (not isinstance(row, dict) or set(row) != {'action', 'shelf', 'slot', 'item', 'slot_id'}
                    or row['action'] != ('load', 'unload')[index]
                    or not isinstance(row['item'], str) or row['item'] not in PRODUCT_SHELVES
                    or type(row['slot']) is not int or type(row['slot_id']) is not int):
                raise ValueError
            layout = LAYOUT.get(row['slot_id'])
            if (not layout or row['shelf'] != layout['shelf_id'] or row['slot'] != layout['slot_index'] + 1
                    or row['item'] != report['receipts'][0]['item']
                    or (index == 0 and row['shelf'] != PRODUCT_SHELVES[row['item']])
                    or (index == 1 and row['slot_id'] != SHIPPING_SLOTS[row['item']])):
                raise ValueError
        return report
    except FileNotFoundError:
        return dict(status='waiting', timestamp=None, receipts=[])
    except (OSError, ValueError, RecursionError):
        return dict(status='failed', timestamp=None, receipts=[])


@router.get('/', include_in_schema=False)
def dashboard():
    return HTMLResponse((BASE / 'control.html').read_text(encoding='utf-8'), headers=HEADERS)


@router.get('/map', dependencies=PROTECTED)
def warehouse(request: Request):
    layout = getattr(request.app.state, 'control_map', None)
    if layout is None:
        layout = json.loads((BASE.parent / 'maps/twin/warehouse_01.json').read_text(encoding='utf-8'))
    return JSONResponse({k: layout[k] for k in ('map_id', 'nodes', 'edges')}, headers=HEADERS)


@router.get('/status', dependencies=PROTECTED)
def status(request: Request):
    app = request.app
    service = app.state.mqtt_service
    mapping = _robot_mapping() or {}
    enabled = bool(mapping) and os.getenv('AGV_TWIN_WEBSOCKET') == '1'
    summary = service.snapshot()
    robots = []
    station = getattr(app.state, 'field_station', None)
    passive_ids = mapping.keys() | summary['robots'].keys() if station is None else set()
    for robot in sorted(passive_ids):
        sample = service.twin_observation(robot)
        observation = sample['observation'] or {}
        received = sample['received_at']
        age = None if received is None else time.monotonic() - received
        fresh = bool(summary['ready'] and sample['connected'] and sample['ready']
                     and observation.get('state_received_live') and age is not None
                     and 0 <= age <= MAX_OBSERVATION_AGE_SECONDS)
        state = observation.get('state') or {}
        projected = None
        if enabled and fresh and robot in mapping:
            projected = _message(robot, observation,
                                 field_mapping=getattr(app.state, 'field_twin_mapping', None))
        robots.append(dict(id=robot, twin=mapping.get(robot), fresh=fresh, age=age,
                           state={k: state.get(k) for k in ('status', 'last_node', 'battery')}
                           if fresh and isinstance(state, dict) else {},
                           position=projected['data'] if projected else None))
    camera = service.vision_snapshot() if hasattr(type(service), 'vision_snapshot') else None
    live = getattr(app.state, 'live_runtime', None)
    result = dict(connected=summary['connected'], ready=summary['ready'],
                             vision=camera, vision_peers=len(getattr(app.state, 'vision_peers', ())),
                             enabled=enabled, peers=len(getattr(app.state, 'twin_peers', ())),
                             live_twin_enabled=live is not None,
                             source=getattr(app.state, 'control_source', 'mqtt'),
                             robots=robots)
    field = field_view(station) if station is not None else None
    if live is not None:
        result['live'] = live_snapshot(live, field)
        if getattr(live, 'manual_transfer', False):
            # Use the same admitted telemetry as the command panel and Unreal.
            # Do not overlay earlier drive-only sessions or passive camera guesses.
            from server.field_projection import attended_view
            result.update(attended_view(live, result['live'], camera))
    if field is not None:
        result.update(field_phase=field['phase'], robots=field['robots'],
                      vision=dict(camera or {}, tracking=field['tracking']))
    check_file = os.getenv('AGV_JETSON_CHECK_FILE')
    if check_file:
        result['jetson_check'] = _jetson_check(Path(check_file))
    return JSONResponse(result, headers=HEADERS)


@vision_router.websocket('/ws/vision/n02')
async def vision_socket(ws: WebSocket):
    # Native Unreal builds may set a loopback Origin. Require their custom header
    # in that case and never authorize a cross-origin browser by its Origin alone.
    scope = dict(ws.scope, type='http', scheme='http',
                 headers=[(k, v) for k, v in ws.scope['headers'] if k.lower() != b'origin'])
    try:
        require_local_observation_access(Request(scope))
    except HTTPException:
        await ws.close(code=1008)
        return
    origins = ws.headers.getlist('origin')
    local_origins = {'http://127.0.0.1', 'http://[::1]',
                     'http://' + ws.headers.getlist('host')[0].lower()}
    if origins and (len(origins) != 1 or origins[0] not in local_origins or
                    ws.headers.getlist('x-agv-vision-client') != ['unreal-n02']):
        await ws.close(code=1008)
        return
    service = ws.app.state.mqtt_service
    if service.vision_snapshot() is None:
        await ws.close(code=1008)
        return
    if not hasattr(ws.app.state, 'vision_peers'):
        ws.app.state.vision_peers = set()
    peers = ws.app.state.vision_peers
    await ws.accept()
    peers.add(id(ws))
    try:
        while True:
            observation = service.vision_snapshot()
            station = getattr(ws.app.state, 'field_station', None)
            if station is not None:
                observation = dict(observation or {}, tracking=field_view(station)['tracking'])
            await ws.send_json({'type': 'vision.observation', 'data': observation})
            try:
                interval = 0.2 if 'tracking' in observation else 0.5
                event = await asyncio.wait_for(ws.receive(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            if event['type'] != 'websocket.disconnect':
                await ws.close(code=1008)
            return
    except WebSocketDisconnect:
        pass
    finally:
        peers.discard(id(ws))
