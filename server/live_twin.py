"""Project authoritative field observations and committed actions into Unreal messages.

This feed is read-only. A UE connection never supplies real stock or authorizes
an order. The transport caller must provide actual, validated robot observations
and invoke confirmed_task only after its durable task-result transaction commits.
"""
import copy
import math
import threading
import time
from collections import deque

from server.map_tracking import DisplayMap, MAP_ID, TTL, robot_mapping
from server.team_shelf_order_slots import PRODUCT_MARKERS


SHELVES = {'N01': 'SHELF_INPUT', 'N02': 'SHELF_MILK', 'N03': 'SHELF_TISSUE',
           'N04': 'SHELF_EGG', 'N05': 'SHELF_JUICE', 'N06': 'SHELF_CUSTOMER'}
PRODUCTS = {name: name.title() for name in PRODUCT_MARKERS}


class LiveTwinGap(RuntimeError):
    """The client missed events; establish a new authoritative observation."""


def _slot(slot_id):
    if type(slot_id) is not int or not 1 <= slot_id <= 24:
        raise ValueError('invalid global shelf slot ID')
    shelf = 'N%02d' % ((slot_id - 1) // 4 + 1)
    return SHELVES[shelf], (slot_id - 1) % 4, shelf


def _message(kind, data):
    return {'type': kind, 'schema_version': '1.0', 'data': data}


class TrackingProjection:
    """Project JetsonTracking snapshots per viewer, separate from dispatch state."""

    def __init__(self):
        self.mapping = robot_mapping()
        self.sent = {}

    def update(self, tracking, now):
        current = {}
        messages = []
        if tracking and tracking.get('map_id') == MAP_ID and tracking.get('state') == 'live':
            # JetsonTracking already handles color lookup, official state precedence
            # and monotonic expiry. A line detection alone never enters robots.
            for pose in tracking.get('robots', []):
                agv = self.mapping.get(pose.get('robot_id'))
                captured = pose.get('captured_at')
                if (not agv or agv != pose.get('agv_id') or agv in current
                        or pose.get('source') not in ('patch', 'node', 'pose','trial_estimate')
                        or type(captured) not in (int, float) or not -.25 <= now - captured < TTL
                        or not all(type(pose.get(k)) in (int, float) and math.isfinite(pose[k])
                                   for k in ('x', 'y'))):
                    continue
                current[agv] = captured
                if self.sent.get(agv) == captured:
                    continue
                messages.append(_message('robot.state', dict(
                    agv_id=agv, mode='external', status=pose.get('vehicle_status', pose['source']),
                    current_node=pose['current_node'],
                    x=pose['x'], y=pose['y'], yaw=pose.get('yaw'), position_valid=True,
                    battery=None, battery_known=False)))
        if tracking and tracking.get('map_id')==MAP_ID and tracking.get('state')=='stopped':
            stop=tracking.get('last_stop') or {}
            agv=self.mapping.get(stop.get('robot_id'))
            stamp=stop.get('captured_at')
            if (agv=='AGV_02' and stop.get('agv_id')==agv and stop.get('robot_id')=='physical-2'
                    and stop.get('source')=='confirmed_stop' and stop.get('current_node') in ('N02','N03','N06')
                    and type(stamp) in (int,float) and 0<=now-stamp<7200
                    and all(type(stop.get(k)) in (int,float) and math.isfinite(stop[k]) for k in ('x','y'))):
                # Negative key deduplicates a historical stop without making
                # it a current camera observation in the risk projection.
                current[agv]=-stamp
                if self.sent.get(agv)!=-stamp:
                    messages.append(_message('robot.state',dict(agv_id=agv,mode='external',
                        status='confirmed_stop',current_node=stop['current_node'],
                        x=stop['x'],y=stop['y'],yaw=stop.get('yaw'),position_valid=True,
                        battery=None,battery_known=False)))
        for agv in self.sent.keys() - current.keys():
            messages.append(_message('robot.state', dict(
                agv_id=agv, mode='external', status='stale', current_node='', position_valid=False,
                battery=None, battery_known=False)))
        self.sent = current
        return messages


def inventory_message(row):
    """Unknown is deliberately not mapped to the legacy Boolean occupied field."""
    shelf, index, _shelf_id = _slot(row.get('slot_id'))
    state, product = row.get('state'), row.get('product_type')
    if state == 'unknown':
        return None
    if state == 'empty' and product is None:
        return _message('shelf.inventory', {'shelf_id': shelf, 'slot_index': index, 'occupied': False})
    if state == 'occupied' and isinstance(product, str) and product in PRODUCTS:
        return _message('shelf.inventory', {'shelf_id': shelf, 'slot_index': index, 'occupied': True,
                                            'product_type': PRODUCTS[product]})
    raise ValueError('invalid shelf inventory row')


def state_message(robot_id, state, mapping, layout):
    if robot_id not in mapping or not isinstance(state, dict):
        raise ValueError('unknown physical robot state')
    source = state
    # The existing display mapper is deliberately nav-only. WORKING denotes
    # the stopped shelf task; project its known node without inventing motion.
    if state.get('status') == 'WORKING' and state.get('edge') is None and state.get('progress') is None:
        source = dict(state, status='WAITING')
    pose = layout.project(source)
    if pose is None:
        return None
    battery = state.get('battery')
    if (battery is not None and (type(battery) not in (float, int)
                                 or not 0 <= battery <= 1 or not math.isfinite(battery))):
        raise ValueError('invalid physical battery fraction')
    carrying = state.get('carrying')
    if carrying is not None and (not isinstance(carrying, str) or carrying not in PRODUCTS):
        raise ValueError('invalid physical carrying observation')
    data = {'agv_id': mapping[robot_id], 'mode': 'external', 'status': state['status'].lower(),
            'current_node': pose['current_node'], 'x': pose['x'], 'y': pose['y'], 'yaw': pose['yaw'],
            'battery': None if battery is None else battery * 100,
            'battery_known': battery is not None, 'carrying': PRODUCTS.get(carrying), 'position_valid': True}
    return _message('robot.state', data)


def action_message(robot_id, result, mapping):
    """The robot must have confirmed the physical pick/place and its after view."""
    if robot_id not in mapping or not isinstance(result, dict) or result.get('type') != 'task_result':
        raise ValueError('invalid task result source')
    if result.get('result') != 'done' or result.get('action') not in ('load', 'unload'):
        return None
    shelf, index, physical_shelf = _slot(result.get('slot_id'))
    if result.get('shelf') != physical_shelf or result.get('slot') != index + 1:
        raise ValueError('task result shelf/slot mismatch')
    after = result.get('shelf_state')
    if (not isinstance(after, dict) or after.get('shelf') != physical_shelf
            or after.get('seen') is not True or not isinstance(after.get('slots'), list)):
        raise ValueError('confirmed action requires observed after state')
    rows = [row for row in after['slots'] if isinstance(row, dict) and row.get('slot_id') == result['slot_id']]
    if len(rows) != 1:
        raise ValueError('confirmed action requires a unique after slot')
    row = rows[0]
    carrying = result.get('carrying')
    product = result.get('item')
    if result['action'] == 'load':
        if product is None:
            product = carrying
        if carrying != product or row.get('state') != 'empty' or row.get('product_type') is not None:
            raise ValueError('pick result and after observation disagree')
        action = 'grab'
    else:
        if product is None:
            product = row.get('product_type')
        if carrying is not None or row.get('state') != 'occupied' or row.get('product_type') != product:
            raise ValueError('place result and after observation disagree')
        action = 'place'
    if not isinstance(product, str) or product not in PRODUCTS:
        raise ValueError('unknown physical product in task result')
    return _message('robot.action', {'agv_id': mapping[robot_id], 'action': action, 'result': 'success',
                                       'product_type': PRODUCTS[product], 'shelf_id': shelf, 'slot_index': index,
                                       'event_id': result.get('event_id'), 'order_id': result.get('order_id')})


class LiveTwin:
    """An ordered projection stream; inventory truth belongs to the caller's DB.

    New clients receive a snapshot instead of replaying non-idempotent grab and
    place animations. Call ``confirmed_task`` prior to any resulting inventory
    snapshot, so Unreal can consume the product from or place it into the slot
    before it receives the corresponding occupancy update.
    """
    def __init__(self, robot_map=None, *, layout=None, clock=time.monotonic, history_size=4096):
        self.mapping = dict(robot_map if robot_map is not None else robot_mapping())
        if (robot_map is None and not self.mapping or not all(isinstance(key, str) and not key.lower().startswith('sim-')
                                        for key in self.mapping)
                or set(self.mapping.values()) - {'AGV_01', 'AGV_02'}
                or len(set(self.mapping.values())) != len(self.mapping)):
            raise ValueError('explicit physical-to-Unreal robot mapping required')
        if type(history_size) is not int or history_size < 1 or not callable(clock):
            raise ValueError('invalid projection settings')
        self.layout = layout if layout is not None else DisplayMap()
        self._clock = clock
        self._lock = threading.RLock()
        self._revision = 0
        self._history = deque(maxlen=history_size)
        self._states = {}
        self._unavailable = {}
        self._state_floor = dict.fromkeys(self.mapping.values(), 0)
        self._slots = {}
        self._actions = {}
        self._observations = {}
        self._confirmed_cargo = {}
        self._pending_slots = {}

    def _append(self, message, *, received=None):
        self._revision += 1
        stamp = self._clock() if received is None else received
        self._history.append((self._revision, stamp, copy.deepcopy(message)))

    def robot_state(self, robot_id, payload):
        message = state_message(robot_id, payload, self.mapping, self.layout)
        with self._lock:
            if message is None:
                status = 'error' if payload.get('status') == 'ERROR' or payload.get('error') else 'unknown'
                self._mark_unavailable(robot_id, status)
                return False
            now = self._clock()
            self._expire_states(now)
            self._unavailable.pop(robot_id, None)
            # A robot may report the new load before its task and after-view
            # are committed. Never turn that report alone into a visible item.
            observed = (payload.get('robot_session'), payload['carrying']) if 'carrying' in payload else None
            self._observations[robot_id] = (payload.get('order_id'), observed)
            confirmed = observed is not None and self._confirmed_cargo.get(robot_id) == observed
            if not confirmed:
                self._confirmed_cargo.pop(robot_id, None)
                message['data']['carrying'] = None
            message['data']['carrying_confirmed'] = confirmed
            self._states[robot_id] = (now, message)
            self._append(message, received=now)
            return True

    def inventory_snapshot(self, snapshot):
        rows = snapshot.get('slots') if isinstance(snapshot, dict) else snapshot
        if not isinstance(rows, list):
            raise ValueError('inventory snapshot slots required')
        parsed = {}
        for row in rows:
            if not isinstance(row, dict) or type(row.get('slot_id')) is not int or row['slot_id'] in parsed:
                raise ValueError('invalid or duplicate inventory slot')
            parsed[row['slot_id']] = inventory_message(row)
        with self._lock:
            for slot_id, message in sorted(parsed.items()):
                self._pending_slots.pop(slot_id, None)
                previous = self._slots.get(slot_id)
                self._slots[slot_id] = message
                if message is not None and previous != message:
                    self._append(message)

    def confirmed_task(self, robot_id, payload):
        message = action_message(robot_id, payload, self.mapping)
        if message is None:
            return False
        event_id = payload.get('event_id')
        session = payload.get('robot_session')
        if not isinstance(event_id, str) or not event_id or not isinstance(session, str) or not session:
            raise ValueError('committed action identity is required')
        key = robot_id, session, event_id
        slot_id = payload['slot_id']
        row = next(row for row in payload['shelf_state']['slots']
                   if isinstance(row, dict) and row.get('slot_id') == slot_id)
        after = inventory_message(row)
        with self._lock:
            if key in self._actions:
                if self._actions[key] != message:
                    raise ValueError('conflicting duplicate physical task result')
                return False
            self._expire_states(self._clock())
            order_id = payload.get('order_id')
            evidence = (session, payload.get('carrying'))
            self._actions[key] = message
            if (robot_id in self._unavailable or robot_id in self._states and
                    (not order_id or 'carrying' not in payload or self._observations[robot_id] != (order_id, evidence))):
                # Never animate a late result on an unavailable or different
                # vehicle session. Stock is projected independently by the caller.
                return False
            self._append(message)
            # A viewer may connect between this commit and the ensuing stock
            # projection. Mask the old slot with the verified after-view only
            # for snapshots; normal viewers still see action before inventory.
            self._pending_slots[slot_id] = after
            if robot_id in self._states:
                received, state = self._states[robot_id]
                self._confirmed_cargo[robot_id] = evidence
                # Do not renew the position TTL or rewrite the pre-commit
                # state in history. The correction follows the action.
                data = dict(state['data'], carrying=PRODUCTS.get(evidence[1]), carrying_confirmed=True)
                state = _message('robot.state', data)
                self._states[robot_id] = (received, state)
                self._append(state, received=received)
            return True

    def invalidate(self):
        """Lose live robot evidence without erasing durable inventory."""
        with self._lock:
            for robot_id in self.mapping:
                self._mark_unavailable(robot_id, 'offline')

    def invalidate_robot(self, robot_id, *, status='unknown'):
        """Lose one robot's live evidence on missing or invalid observations."""
        if status not in ('offline', 'stale', 'error', 'unknown'):
            raise ValueError('invalid unavailable robot status')
        with self._lock:
            if robot_id in self.mapping:
                self._mark_unavailable(robot_id, status)

    def _mark_unavailable(self, robot_id, status):
        """Invalidate coordinates and report status without inventing a pose."""
        self._states.pop(robot_id, None)
        self._observations.pop(robot_id, None)
        self._confirmed_cargo.pop(robot_id, None)
        message = _message('robot.state', {'agv_id': self.mapping[robot_id], 'mode': 'external',
                                            'status': status, 'current_node': '', 'position_valid': False,
                                            'battery': None, 'battery_known': False, 'carrying_confirmed': False})
        if message != self._unavailable.get(robot_id):
            self._state_floor[self.mapping[robot_id]] = self._revision
            self._unavailable[robot_id] = message
            self._append(message)

    def _expire_states(self, now):
        expired = [robot_id for robot_id, (received, _message) in self._states.items()
                   if not 0 <= now - received <= TTL]
        for robot_id in expired:
            self._mark_unavailable(robot_id, 'stale')

    def events_since(self, revision=None):
        """Return a revision and messages atomically, or report a client gap."""
        with self._lock:
            now = self._clock()
            self._expire_states(now)
            if revision is None:
                slots = {**self._slots, **self._pending_slots}
                messages = [m for _slot_id, m in sorted(slots.items()) if m is not None]
                for robot_id in sorted(self.mapping):
                    if robot_id in self._states:
                        messages.append(self._states[robot_id][1])
                    elif robot_id in self._unavailable:
                        messages.append(self._unavailable[robot_id])
            elif (type(revision) is not int or not 0 <= revision <= self._revision
                  or (self._history and revision < self._history[0][0] - 1)):
                raise LiveTwinGap('projection event history unavailable')
            else:
                live_ids = {self.mapping[robot] for robot, (received, _message) in self._states.items()
                            if 0 <= now - received <= TTL}
                messages = []
                for seq, received, message in self._history:
                    if seq <= revision:
                        continue
                    data = message['data']
                    if message['type'] == 'robot.action' or data.get('position_valid') is True:
                        agv = data['agv_id']
                        if seq <= self._state_floor[agv]:
                            continue
                        if message['type'] == 'robot.state' and (agv not in live_ids or not 0 <= now - received <= TTL):
                            continue
                    messages.append(message)
            return self._revision, copy.deepcopy(messages)
