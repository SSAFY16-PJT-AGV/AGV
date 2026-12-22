"""Read-only Jetson patch/node observations for the warehouse_01 display.

The two maps are not interchangeable navigation graphs. Only project a
reported node or a known directed edge onto its display counterpart.
"""
import json
import math
import os
from pathlib import Path
import re
import time


MAP_ID = 'warehouse_01'
TTL = 1.2
MAPS = Path(__file__).resolve().parents[1] / 'maps'
# Four bends are explicit junctions only in the Unreal drawing.
BENDS = {('N05', 'N08'): 'J04', ('N08', 'N06'): 'J05',
         ('N02', 'N07'): 'J08', ('N07', 'N01'): 'J01'}


def robot_mapping():
    first = os.getenv('AGV_JETSON_01', 'physical-1')
    second = os.getenv('AGV_JETSON_02')
    ids = [first]
    # A one-click field session configures only slot 1. If its actual MQTT ID
    # is physical-2, leave the unconfigured second slot unmapped.
    if second is not None or first != 'physical-2':
        ids.append(second if second is not None else 'physical-2')
    if len(set(ids)) != len(ids) or any(not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', rid)
                                        or rid.lower().startswith('sim-') for rid in ids):
        raise ValueError('Expected two distinct Jetson ids (AGV_JETSON_01, AGV_JETSON_02)')
    return dict(zip(ids, ('AGV_01', 'AGV_02')))


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _load(name):
    return json.loads((MAPS / name).read_text(encoding='utf-8'))


def _along(points, fraction):
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
    remaining = fraction * sum(lengths)
    for i, length in enumerate(lengths):
        if remaining <= length or i == len(lengths) - 1:
            x, y = points[i]
            dx, dy = points[i+1][0] - x, points[i+1][1] - y
            t = min(1., remaining / length)
            return x + t*dx, y + t*dy, math.degrees(math.atan2(dy, dx))
        remaining -= length


class DisplayMap:
    def __init__(self):
        twin = _load('twin/warehouse_01.json')
        field = _load('mat_ssafy_v3.json')
        legacy = _load('mat_ssafy_v2.json')
        if (twin['map_id'] != MAP_ID or twin['coordinate_unit'] != 'meter'
                or (field['map_id'], field['version']) != ('mat_ssafy_v3', 0)
                or (legacy['map_id'], legacy['version']) != ('mat_ssafy_v2', 0)):
            raise ValueError('unexpected map revision for Jetson display')
        self.xy = {n['id']: (n['x'], n['y']) for n in twin['nodes']}
        colors = {n['color']: n['id'] for n in twin['nodes'] if n.get('color')}
        self.colors = colors
        self.v3 = {n['id'] for n in field['nodes']}
        self.v2 = {}
        for n in legacy['nodes']:
            if n.get('color') in colors:
                target = colors[n['color']]
                self.v2[n['id']] = target
                self.v2['D_' + n['id']] = 'D' + target[1:]
        for n in field['nodes']:
            if n['id'] not in self.xy or (n.get('color') and colors.get(n['color']) != n['id']):
                raise ValueError('field node does not match warehouse_01')
        pieces = {}
        for edge in twin['edges']:
            a, b = edge['from'], edge['to']
            line = [self.xy[a]] + [(p['x'], p['y']) for p in edge['points']] + [self.xy[b]]
            pieces[a, b], pieces[b, a] = line, line[::-1]
        self.lines = {}
        for edge in field['edges']:
            a, b = edge['from'], edge['to']
            bend = BENDS.get((a, b)) or BENDS.get((b, a))
            line = pieces[a, bend][:-1] + pieces[bend, b] if bend else pieces[a, b]
            if any(p == q for p, q in zip(line, line[1:])):
                raise ValueError('degenerate twin edge')
            self.lines[a, b] = line
            if edge.get('bidirectional'):
                self.lines[b, a] = line[::-1]

    def project(self, state):
        if state.get('status') not in ('IDLE', 'WAITING', 'MOVING') or state.get('error'):
            return None
        last = state.get('last_node')
        if not isinstance(last, str):
            return None
        ref = state.get('map_id')
        if ref == 'mat_ssafy_v2@v0' and last in self.v2:
            # v2 has a different origin, size and topology. Never use raw x/y.
            node = self.v2[last]
            x, y = self.xy[node]
            return dict(current_node=node, source='patch', x=x, y=y, yaw=None)
        if ref != 'mat_ssafy_v3@v0' or last not in self.v3:
            return None
        pose = state.get('pose')
        heading = None
        if pose is not None:
            if (not isinstance(pose, dict) or not _number(pose.get('x'), -1000, 3000)
                    or not _number(pose.get('y'), -1000, 2100)):
                return None
            heading = pose.get('th')
            if heading is not None and not _number(heading, -180, 180):
                return None
        edge = state.get('edge')
        progress = state.get('progress')
        if edge is not None:
            if (not isinstance(edge, list) or len(edge) != 2 or edge[0] != last
                    or not isinstance(edge[1], str) or (last, edge[1]) not in self.lines
                    or state.get('next_node') not in (None, edge[1])):
                return None
        if progress is not None:
            if edge is None or not _number(progress, 0., 1.):
                return None
            x, y, yaw = _along(self.lines[last, edge[1]], progress)
            return dict(current_node=last, source='pose', x=round(x, 6), y=round(y, 6),
                        yaw=round(yaw, 3))
        x, y = self.xy[last]
        source = 'patch' if pose and pose.get('src') == 'patch' else 'node'
        return dict(current_node=last, source=source, x=x, y=y, yaw=heading)


class JetsonTracking:
    """Used under MqttService's lock. Never creates orders or publishes MQTT."""
    def __init__(self):
        self.layout = DisplayMap()
        self.robots = robot_mapping()
        self.passive = os.getenv('AGV_PASSIVE_PATCH') == '1'
        self.reset()

    def reset(self):
        self.reset_official()
        self.reset_patches()

    def reset_official(self):
        self.samples = {}
        self.sequence = {}
        self.offline = set()

    def reset_patches(self):
        self.patch_ready = False
        self.patches = {}
        self.last_patch = {}

    def accept_patch(self, robot, data):
        """A camera-only reader is never evidence of a connected robot controller."""
        if not self.patch_ready or robot not in self.robots:
            return
        if (not isinstance(data, dict)
                or set(data) - {'approach_mm', 'lateral_mm', 'heading_deg'} != {'map_id', 'captured_at', 'color', 'line'}
                or data['map_id'] != 'mat_ssafy_v3@v0'
                or not _number(data['captured_at'], 0, 1e11)
                or type(data['line']) is not bool
                or (data['color'] is not None and
                    (not isinstance(data['color'], str) or data['color'] not in self.layout.colors))):
            self.patches.pop(robot, None)
            return
        node = self.layout.colors.get(data['color'])
        approach = data.get('approach_mm')
        lateral = data.get('lateral_mm')
        # The legacy J05 -> N06 calibration implicitly faces left.
        heading = data.get('heading_deg', 180)
        allowed = (90, -90) if node in ('N07', 'N08') else (0, 180)
        if ('heading_deg' in data and (not node or approach is None or lateral is None
                                       or type(heading) is not int or heading not in allowed)
                or approach is not None and (type(approach) is not int or not 80 <= approach <= 420
                                             or self.robots[robot] != 'AGV_01'
                                             or 'heading_deg' not in data and node != 'N06')
                or 'lateral_mm' in data and (approach is None or type(lateral) is not int
                                             or not -120 <= lateral <= 120)):
            self.patches.pop(robot, None)
            return
        captured = data['captured_at']
        if captured <= self.last_patch.get(robot, -1):
            return
        age = time.time() - captured
        if not -0.25 <= age < TTL:
            self.patches.pop(robot, None)
            return
        self.last_patch[robot] = captured
        reader = dict(robot_id=robot, color=data['color'], line=data['line'])
        position = None
        # Explicit null means the reader saw a colour but could not measure range.
        if node and ('approach_mm' not in data or approach is not None):
            x, y = self.layout.xy[node]
            position = dict(robot_id=robot, agv_id=self.robots[robot], current_node=node,
                            x=x, y=y, yaw=None, source='patch', captured_at=captured)
            if approach is not None:
                # Forward is (ux, uy), right is (-uy, ux) in display coordinates.
                ux, uy = {0: (1, 0), 180: (-1, 0), 90: (0, 1), -90: (0, -1)}[heading]
                right = lateral or 0
                position.update(x=round(x - (approach * ux - right * uy) / 1000, 6),
                                y=round(y - (approach * uy + right * ux) / 1000, 6),
                                yaw=float(heading), approach_mm=approach)
                if lateral is not None:
                    position['lateral_mm'] = lateral
        self.patches[robot] = (time.monotonic() + TTL - max(0, age), reader, position)

    def accept(self, robot, kind, value, retained):
        if robot not in self.robots:
            return
        if kind == 'conn':
            if value == 'offline':
                self.samples.pop(robot, None)
                self.offline.add(robot)
            elif value == 'online':
                self.offline.discard(robot)
            return
        if retained or robot in self.offline:
            return
        session, ts = value.get('robot_session'), value.get('ts')
        received_at = time.time()
        captured_at = received_at
        if ts is not None:
            if (not _number(ts, 0, 1e11) or (session is not None and
                    (not isinstance(session, str) or not 1 <= len(session) <= 128))):
                self.invalidate(robot)
                return
            previous = self.sequence.get(robot)
            if previous is not None and session == previous[0] and ts <= previous[1]:
                return  # A duplicate must not refresh an expired position.
            # State timestamps are Unix seconds (and optional on older
            # robots). Never give a delayed state a fresh receipt timestamp.
            if not -0.25 <= received_at - ts < TTL:
                return
            self.sequence[robot] = (session, ts)
            captured_at = ts
        position = self.layout.project(value)
        if position:
            position.update(robot_id=robot, agv_id=self.robots[robot], captured_at=captured_at)
        self.samples[robot] = (time.monotonic() - max(0, received_at - captured_at), position)

    def invalidate(self, robot):
        if robot in self.robots:
            self.samples[robot] = (time.monotonic(), None)

    def snapshot(self, ready):
        now = time.monotonic()
        state = 'disconnected' if not ready else 'waiting'
        live = []
        if ready:
            for robot in self.robots:
                if robot not in self.samples:
                    continue
                received, position = self.samples[robot]
                if not 0 <= now - received < TTL:
                    if state == 'waiting':
                        state = 'stale'
                elif position:
                    live.append(dict(position))
                else:
                    state = 'invalid'
        result = dict(map_id=MAP_ID, robots=live)
        if self.passive:
            result['patch_readers'] = []
            official = {pose['robot_id'] for pose in live}
            for robot in self.robots:
                if not self.patch_ready or robot not in self.patches:
                    continue
                deadline, reader, position = self.patches[robot]
                if now >= deadline:
                    if state == 'waiting':
                        state = 'stale'
                    continue
                result['patch_readers'].append(dict(reader))
                if position and robot not in official:
                    live.append(dict(position))
            if result['patch_readers'] and not live:
                state = 'waiting'
        result['state'] = 'live' if live else state
        return result
