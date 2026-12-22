"""Project an accepted FieldStation report onto the one-click warehouse map."""
from functools import lru_cache
import time

from server.map_tracking import DisplayMap, MAP_ID, TTL, robot_mapping


@lru_cache(maxsize=1)
def _layout():
    return DisplayMap()


def _project(row, last):
    # The station may hide or clamp distance-based progress at a landmark.
    # Never let an older MQTT sample undo that decision on the display.
    node, position = row.get('node'), row.get('position')
    if not node or not position or row.get('status') not in ('IDLE', 'MOVING', 'WAITING'):
        return None
    pose = last.get('pose') or {}
    if (last.get('last_node') != node or any(
            type(pose.get(k)) not in (int, float) or pose[k] / 1000 != position.get(k)
            for k in ('x', 'y'))):
        last = dict(last, last_node=node, edge=None, progress=None, pose=None)
    return _layout().project(last)


def field_view(station):
    """One owner of the vehicle position, independent of the Pi broker."""
    report = station.status_snapshot()
    row, last = report['robot'], report.get('last') or {}
    age, stamp = row.get('age'), report.get('captured_at')
    rid = station.base.split('/')[1]
    twin = robot_mapping().get(rid)
    linked = report['broker'] and row['link'] != 'OFFLINE'
    fresh = bool(linked and row['link'] == 'ONLINE' and twin and row.get('id') == twin
                 and type(age) in (int, float) and 0 <= age < TTL
                 and type(stamp) in (int, float) and -.25 <= time.time() - stamp < TTL)
    position = _project(row, last) if fresh else None
    tracking = dict(map_id=MAP_ID, state='stale' if linked else 'disconnected', robots=[])
    robots = []
    if fresh:
        if position:
            position.update(robot_id=rid, agv_id=twin, captured_at=stamp,
                            vehicle_status=row['status'].lower())
        tracking.update(state='live' if position else 'invalid', robots=[position] if position else [])
        battery = last.get('battery')
        state = dict(status=row.get('status'), last_node=row.get('node'),
                     battery=battery if type(battery) in (int, float) and 0 <= battery <= 1 else None)
        robots.append(dict(id=rid, twin=twin, fresh=True, age=age, state=state, position=position))
    # The Unreal HUD distinguishes supervised control from passive monitoring.
    # This is a mode indicator, never permission to submit another order.
    phase = report['phase']
    supervised = bool(fresh and report.get('editor') and last.get('hold_ready') is True
                      and not last.get('error') and not last.get('rejected')
                      and row.get('status') in ('IDLE', 'MOVING', 'WAITING')
                      and (phase in ('READY', 'PARKED') or phase.startswith('TO_')))
    return dict(phase=phase, tracking=tracking, robots=robots, manual_drive_enabled=supervised)


def live_snapshot(runtime, field):
    snapshot = runtime.snapshot()
    if field is not None:
        return dict(snapshot, manual_drive_enabled=field['manual_drive_enabled'])
    return snapshot
