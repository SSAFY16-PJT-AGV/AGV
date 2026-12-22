"""Independent, receive-only AGVView stream for local V3 editor clients."""
import asyncio
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path

from fastapi import HTTPException, WebSocketDisconnect

from server.field_twin_mapping import load_field_twin_mapping
from server.observation_access import require_local_observation_access
from server.twin_websocket import _message, MAX_OBSERVATION_AGE_SECONDS
from server.ultrasonic_risk import risk_message

EXAMPLES = Path(__file__).resolve().parent / 'examples'
PROJECTION = json.loads((EXAMPLES / 'mat_ssafy_v3_unreal_sim.json').read_bytes())
NODES = frozenset(n['id'] for n in PROJECTION['nodes'])
IDS = ('AGV_01', 'AGV_02')
MAP = 'mat_ssafy_v3@v0'
MODE_IDS = {'PHYSICAL': ('physical-1', 'physical-2'), 'SIMULATION': ('sim-r1', 'sim-r2')}


def v3_mapping():
    return load_field_twin_mapping(EXAMPLES / 'field_unreal_v3.json', PROJECTION)[1]


def _finite(value):
    return type(value) in (int, float) and abs(value) < 1e15 and math.isfinite(value)


def _node(value):
    return value if isinstance(value, str) and value in NODES else None


def robot_frame(name, snapshot, mapping, now, sensor=None):
    """A recent link report may have neither a position nor a heading."""
    obs = snapshot.get('observation') or {}
    state = obs.get('state') or {}
    at = snapshot.get('received_at')
    age = now - at if _finite(at) and at <= now else None
    row = dict(id=name, link='OFFLINE', status=None, node=None, position=None, battery=None,
               age=age, risk=None, plan=[], held=None, waiting_for=None, reason=None)
    if (not snapshot['connected'] or not snapshot['ready'] or not obs.get('state_received_live')
            or obs.get('connection_report') == 'offline'):
        return row
    if age is None or age > MAX_OBSERVATION_AGE_SECONDS:
        row['link'] = 'STALE'
        return row
    if state.get('map_id') != MAP or mapping.map_ref != MAP:
        row['link'] = 'MAP ERROR'
        return row
    row['link'] = 'ONLINE'
    status = state.get('status')
    if isinstance(status, str) and re.fullmatch('[A-Za-z0-9_-]{1,32}', status):
        row['status'] = status
    if status == 'OBSERVATION_ONLY':
        return row
    loc = _message(name, obs, field_mapping=mapping, editor=True)
    if loc is None:
        return row
    data = loc['data']
    if not (-.04 <= data['x'] <= 2.022 and -.04 <= data['y'] <= 1.056):
        return row
    row['position'] = {k: data[k] for k in ('x', 'y', 'yaw')}
    row['node'] = _node(data['current_node'])
    row['battery'] = data['battery'] if _finite(data['battery']) and 0 <= data['battery'] <= 100 else None
    row['plan'] = [n for n in (_node(state.get('next_node')), _node(state.get('released_until'))) if n]
    if sensor and data['yaw'] is not None:
        ts, distance = sensor.get('received_at'), sensor.get('distance')
        if (_finite(ts) and 0 <= now - ts <= MAX_OBSERVATION_AGE_SECONDS and abs(ts - at) <= .25
                and _finite(distance) and 2 <= distance < 199):
            row['risk'] = risk_message(name, distance, data)['data']
    return row


def planned_nodes(fleet, robot_id, current):
    """Avoid guessing which visit a position belongs to on a repeated route."""
    if not current or fleet.get('stale') is not False or fleet.get('connected') is not True:
        return []
    for robot in fleet.get('robots') or []:
        if robot.get('robot_id') != robot_id or robot.get('current_node') != current:
            continue
        route = robot.get('route')
        if isinstance(route, list) and route.count(current) == 1 and all(_node(n) for n in route):
            i = route.index(current)
            return route[i+1:i+4]
    return []


def allocation_view(runtime):
    """Only verified server reservations count. Never infer ownership from position."""
    from server.order_demo_map import read_map
    try:
        snapshot = read_map(runtime)
        if snapshot['map_id'] != MAP:
            return {}, {}
        held = {rid: [] for rid in MODE_IDS['SIMULATION']}
        for item in snapshot['occupancy']:
            if item['robot_id'] in held and item['kind'] == 'node' and _node(item['resource_id']):
                held[item['robot_id']].append(item['resource_id'])
    except (ValueError, RuntimeError, OSError, KeyError, sqlite3.Error):
        return {}, {}
    # The wait graph is a separate snapshot. Suppress inconsistent ownership.
    try:
        graph = runtime.wait_graph()
    except (ValueError, RuntimeError, OSError, KeyError, sqlite3.Error):
        return held, {}
    waiting = {}
    names = dict(zip(MODE_IDS['SIMULATION'], IDS))
    if graph['scope'] == 'isolated_simulation' and graph['status'] in ('observed', 'cycle_candidate'):
        owners = {(x['kind'], x['resource_id']): x['robot_id'] for x in snapshot['occupancy']}
        for entry in graph['waiting']:
            for blocker in entry['blockers']:
                owner = blocker['owner_robot_id']
                kind, key = blocker['resource']
                if (owner in names and owner != entry['robot_id'] and
                        owners.get((kind, key)) == owner):
                    label = key if _node(key) else kind.upper()
                    waiting[entry['robot_id']] = (names[owner], label)
                    break
    return held, waiting


async def serve_editor(ws):
    state = ws.app.state
    replay = getattr(state, 'editor_replay', None)
    mode = 'REPLAY' if replay is not None else os.getenv('AGV_TWIN_EDITOR_MODE', '')
    service = getattr(state, 'mqtt_service', None)
    try:
        require_local_observation_access(ws)
        if (ws.query_params.getlist('view') != ['editor-v1'] or 'origin' in ws.headers
                or (replay is None and (os.getenv('AGV_TWIN_WEBSOCKET') != '1'
                    or mode not in MODE_IDS or service is None))
                or (mode == 'PHYSICAL' and not service.physical_observations()['enabled'])):
            raise HTTPException(403)
    except HTTPException:
        await ws.close(code=1008)
        return

    mapping = (getattr(state, 'field_twin_mapping', None) if mode == 'SIMULATION' else None) or v3_mapping()
    demo = getattr(state, 'demo', None)
    runtime = getattr(demo, 'map_runtime', None) or getattr(state, 'sim_runtime', None)
    await ws.accept()
    last_map, held, waiting = -1., {}, {}
    try:
        while True:
            if replay is not None:
                frame = replay.sample()
            else:
                if mode == 'SIMULATION' and runtime is not None and time.monotonic() - last_map >= .5:
                    held, waiting = await asyncio.to_thread(allocation_view, runtime)
                    last_map = time.monotonic()
                fleet = demo.snapshot() if mode == 'SIMULATION' and demo is not None else {}
                robots = []
                for name, key in zip(IDS, MODE_IDS[mode]):
                    obs = service.twin_observation(key)
                    sensor = service.risk_observation(key) if mode == 'SIMULATION' else None
                    row = robot_frame(name, obs, mapping, time.monotonic(), sensor)
                    row['plan'] = planned_nodes(fleet, key, row['node']) or row['plan']
                    row['held'] = held.get(key)
                    if key in waiting and row['link'] == 'ONLINE':
                        row['waiting_for'], row['reason'] = waiting[key]
                    robots.append(row)
                frame = dict(mode=mode, robots=robots, map_id=MAP)
            frame.update(type='editor.v1', sent_at=time.time())
            await asyncio.wait_for(ws.send_json(frame), timeout=1)
            try:
                event = await asyncio.wait_for(ws.receive(), timeout=.1)
                if event['type'] != 'websocket.disconnect':
                    await ws.close(code=1008)
                return
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, TimeoutError, OSError):
        return
