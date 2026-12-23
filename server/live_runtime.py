"""Actual camera → inventory → reserved physical AGV → verified result lifecycle."""
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid

from server.allocation_store import AllocationConflict
from server.field_map_planner import NoFieldRouteError, plan_field_route
from server.live_inventory import LiveInventory, PlanConflict, PRODUCT_SHELVES, SHIPPING_SLOTS
from server.live_mqtt import LiveMqtt
from server.live_route_store import LiveRouteStore
from server.live_twin import LiveTwin
from server.operation_log_store import OperationLogStore


LOG = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate live configuration key')
        result[key] = value
    return result


def _read(path):
    raw = path.read_bytes()
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError('live configuration file too large')
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_pairs)


class _JournalLease:
    """A host-wide file lock keeps two server workers from commanding one fleet."""
    def __init__(self, path):
        self.stream = open(str(path) + '.lock', 'a+b')
        try:
            if not self.stream.tell():
                self.stream.write(b'1')
                self.stream.flush()
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            raise RuntimeError('another process owns the live route journal') from exc

    def close(self):
        self.stream.close()


def load_live_runtime():
    path = os.getenv('AGV_LIVE_CONFIG')
    if not path:
        return None
    if os.getenv('AGV_SIM_CONFIG'):
        raise ValueError('live and simulation runtimes require separate server processes and brokers')
    path = Path(path).resolve()
    cfg = _read(path)
    required = {'map_file', 'route_database', 'inventory_database', 'robots', 'cameras'}
    allowed = required | {'dispatch_enabled', 'stock_target', 'state_max_age', 'leg_timeout', 'inventory_max_age', 'auto_observe', 'manual_transfer'}
    if (not isinstance(cfg, dict) or not required.issubset(cfg) or set(cfg) - allowed
            or type(cfg.get('dispatch_enabled', False)) is not bool or type(cfg.get('auto_observe', True)) is not bool):
        raise ValueError('invalid live configuration')
    for key in ('map_file', 'route_database', 'inventory_database'):
        if not isinstance(cfg[key], str) or not cfg[key].strip() or cfg[key] == ':memory:':
            raise ValueError('invalid live path')
    routes = (path.parent / cfg['route_database']).resolve()
    inventory = (path.parent / cfg['inventory_database']).resolve()
    if routes == inventory:
        raise ValueError('route and inventory journals require distinct files')
    map_data = _read((path.parent / cfg['map_file']).resolve())
    if map_data != _read(ROOT / 'maps/mat_ssafy_v3.json'):
        raise ValueError('live integration requires the team physical v3 map without synthetic waiting zones')
    return LiveRuntime(routes, inventory, map_data, cfg['robots'], cfg['cameras'],
                       dispatch_enabled=cfg.get('dispatch_enabled', False),
                       stock_target=cfg.get('stock_target', 4), state_max_age=cfg.get('state_max_age', 3),
                       leg_timeout=cfg.get('leg_timeout', 180), inventory_max_age=cfg.get('inventory_max_age', 5),
                       auto_observe=cfg.get('auto_observe', True), manual_transfer=cfg.get('manual_transfer',False))


class LiveRuntime:
    def __init__(self, route_db, inventory_db, map_data, robots, cameras, *, dispatch_enabled=False,
                 stock_target=4, state_max_age=3, leg_timeout=180, inventory_max_age=5,
                 auto_observe=True, clock=time.time, monotonic=time.monotonic, transport_factory=None,
                 manual_transfer=False):
        identities = {'physical-1': 'AGV_01', 'physical-2': 'AGV_02'}
        if type(manual_transfer) is not bool or manual_transfer and (
                not dispatch_enabled or auto_observe or not isinstance(robots, dict) or not robots
                or any(r not in identities or not isinstance(spec, dict) or spec.get('twin_id') != identities[r]
                       for r, spec in robots.items())):
            raise ValueError('attended operation requires matching physical robot and twin identities')
        self.manual_transfer=manual_transfer
        self.manual_job=None
        self.manual_preview=None
        self.hold_attempts=set()
        if manual_transfer:
            from agv.link import MapGeometry
            self.geometry = MapGeometry(map_data)
        if (type(dispatch_enabled) is not bool or type(stock_target) is not int or not 1 <= stock_target <= 4
                or not _finite(state_max_age) or not 0 < state_max_age <= 10
                or not _finite(leg_timeout) or not 10 <= leg_timeout <= 600 or type(auto_observe) is not bool):
            raise ValueError('invalid live runtime limits')
        if not isinstance(robots, dict) or len(robots) > 2 or not isinstance(cameras, dict) or not cameras:
            raise ValueError('explicit live robots and camera shelf bindings required')
        if not robots and (dispatch_enabled or auto_observe):
            raise ValueError('camera-only live mode requires dispatch and auto-observe disabled')
        self.map = map_data
        self.map_ref = '{}@v{}'.format(map_data['map_id'], map_data['version'])
        self.robots = {}
        for robot, spec in robots.items():
            if (not isinstance(robot, str) or not re.fullmatch(r'physical-[A-Za-z0-9_.-]{1,52}', robot)
                    or not isinstance(spec, dict) or not {'start_node', 'incoming_edge', 'twin_id'}.issubset(spec)
                    or set(spec) - {'start_node', 'incoming_edge', 'twin_id', 'parking_node'}
                    or spec['twin_id'] not in ('AGV_01', 'AGV_02')):
                raise ValueError('invalid physical robot configuration')
            route = plan_field_route(map_data, map_ref=self.map_ref, incoming_edge=spec['incoming_edge'],
                                     goal=spec['start_node'])
            if route.nodes != (spec['start_node'],):
                raise ValueError('configured incoming edge does not end at the initial robot node')
            self.robots[robot] = dict(spec)
            self.robots[robot].setdefault('parking_node', 'D07' if spec['twin_id'] == 'AGV_01' else 'D08')
            if self.robots[robot]['parking_node'] not in ('D07', 'D08'):
                raise ValueError('repositioning requires a confirmed charging spur D07 or D08')
        if len({p['twin_id'] for p in self.robots.values()}) != len(robots):
            raise ValueError('physical robot actors must be unique')
        if len({p['start_node'] for p in self.robots.values()}) != len(robots):
            raise ValueError('physical starting nodes must be unique')
        camera_shelves = {}
        for shelf, camera in cameras.items():
            if not isinstance(camera, str) or not isinstance(shelf, str):
                raise ValueError('invalid camera binding')
            camera_shelves.setdefault(camera, []).append(shelf)
        self.dispatch_enabled, self.target = dispatch_enabled, stock_target
        self.auto_observe = auto_observe
        self.camera_shelves = frozenset(cameras)
        self.observation_attempts = {}
        self.state_max_age, self.leg_timeout = state_max_age, leg_timeout
        self.clock, self.monotonic = clock, monotonic
        self.lock = threading.RLock()
        self.states, self.online = {}, {}
        self.state_sessions, self.state_times, self.retired_sessions = {}, {}, {}
        self.wake, self.stopped = threading.Event(), threading.Event()
        self.thread = None
        self.practice_camera = None
        self.last_error = None
        self.lease = _JournalLease(route_db)
        try:
            robot_map = {r: v['twin_id'] for r, v in self.robots.items()}
            self.operation_logs = OperationLogStore(route_db, robot_map, monotonic=monotonic,
                source='simulation' if os.getenv('AGV_LIVE_DEMO') == '1' else 'live')
            self.routes = LiveRouteStore(route_db, map_data, operation_logs=self.operation_logs)
            self.inventory = LiveInventory(inventory_db, camera_shelves, clock=clock,
                                           max_age_seconds=inventory_max_age, map_id=self.map_ref)
            self.twin = LiveTwin(robot_map)
            factory = transport_factory or LiveMqtt.from_env
            self.mqtt = factory(robots, cameras, on_message=self.on_message,
                                on_disconnect=self.on_disconnect, on_invalid=self.on_invalid, enabled=True)
        except BaseException:
            self.lease.close()
            raise

    def start(self):
        try:
            self.mqtt.start()
            self.thread = threading.Thread(target=self._worker, name='physical-replenishment', daemon=True)
            self.thread.start()
        except BaseException:
            self.stop()
            raise
        return self

    def stop(self):
        self.stopped.set()
        self.wake.set()
        try:
            self.mqtt.stop()
        finally:
            if self.thread is not None:
                self.thread.join()
            self.lease.close()

    def _block(self, leg, reason, *, failed=False):
        self.routes.block(leg['order_id'], failed=failed)
        if leg['phase'] not in ('observe', 'move') and self.inventory.get_job(leg['job_id'])['state'] in ('picking', 'carried', 'placing', 'unknown'):
            self.inventory.mark_unknown(leg['job_id'], reason)

    def _project_inventory(self, confirmed_slots=()):
        snapshot = self.inventory.snapshot()
        # Camera frames can observe a product moving before the correlated arm
        # result. Hold claimed-slot visual changes until the action is emitted.
        rows = [row for row in snapshot['slots']
                if row['claimed_by'] is None or row['slot_id'] in confirmed_slots]
        self.twin.inventory_snapshot({'slots': rows})

    def on_disconnect(self, generation):
        with self.lock:
            self.manual_preview = None
            self.states.clear()
            self.online.clear()
            self.inventory.invalidate_observations()
            self.twin.invalidate()
            self._project_inventory()
            for leg in self.routes.active():
                self._block(leg, 'live MQTT connection lost; route retained')
            # A picked load waiting between legs is still an unfinished job.
            for job in self.inventory.snapshot()['jobs']:
                if job['state'] in ('picking', 'carried', 'placing'):
                    self.inventory.mark_unknown(job['job_id'], 'live MQTT connection lost')
        self.wake.set()

    def _invalidate_robot(self, robot, reason, *, connection=False, status='unknown'):
        self.manual_preview = None
        self.states.pop(robot, None)
        if connection:
            self.online.pop(robot, None)
        self.twin.invalidate_robot(robot, status=status)
        for leg in self.routes.active():
            if leg['robot'] == robot:
                self._block(leg, reason)
        for job in self.inventory.snapshot()['jobs']:
            if job['robot_id'] == robot and job['state'] in ('picking', 'carried', 'placing'):
                self.inventory.mark_unknown(job['job_id'], reason)

    def on_invalid(self, kind, source, generation):
        """A live malformed packet invalidates that device's preceding evidence."""
        with self.lock:
            if generation != self.mqtt.generation or not self.mqtt.ready:
                return
            self.last_error = 'invalid live {} report from {}'.format(kind, source)
            if kind == 'vision':
                self.inventory.invalidate_observations(source)
                self._project_inventory()
            else:
                self._invalidate_robot(source, self.last_error, connection=kind == 'conn')
        self.wake.set()

    def on_message(self, kind, source, payload, generation):
        with self.lock:
            if generation != self.mqtt.generation or not self.mqtt.ready:
                return
            if kind == 'vision':
                try:
                    self.inventory.ingest('vision/shelf/' + source, payload)
                except ValueError as exc:
                    self.last_error = str(exc)
                    self.inventory.invalidate_observations(source)
                    self._project_inventory()
                    return
                self._project_inventory()
            elif kind == 'conn':
                previous = self.online.get(source)
                self.online[source] = (generation, payload == 'online')
                if payload != 'online':
                    self._invalidate_robot(source, 'physical robot disconnected', status='offline')
                elif previous != (generation, True):
                    # A state sample may reach us before the connection report.
                    # Project it only when both belong to the current generation.
                    state = self._current(source)
                    if state is not None:
                        self.twin.robot_state(source, state)
            elif kind == 'state':
                session = payload['robot_session']
                if session in self.retired_sessions.get(source, set()):
                    return
                prior_session = self.state_sessions.get(source)
                previous = self.state_times.get((source, session))
                # An out-of-order sample cannot refresh or invalidate a newer
                # accepted sample. A new session or malformed newer state can.
                if previous is not None and _finite(payload.get('ts')) and payload['ts'] <= previous:
                    return
                if payload.get('map_id') != self.map_ref or not self._timestamp_fresh(payload.get('ts')):
                    self._invalidate_robot(source, 'physical state map or timestamp differs',
                                           status='stale' if payload.get('map_id') == self.map_ref else 'unknown')
                    return
                if prior_session is not None and prior_session != session:
                    self.retired_sessions.setdefault(source, set()).add(prior_session)
                    self._invalidate_robot(source, 'physical robot session changed')
                self.state_sessions[source] = session
                self.state_times[source, session] = payload['ts']
                self.states[source] = (generation, self.monotonic(), payload)
                if self.online.get(source) == (generation, True):
                    self.twin.robot_state(source, payload)
            elif kind in ('event', 'task', 'shelf'):
                leg = self.routes.leg(payload['order_id'])
                if leg is None or leg['robot'] != source or leg['session'] != payload['robot_session']:
                    return
                if payload.get('map_id') != self.map_ref or leg['generation'] != generation:
                    return
                try:
                    self.routes.record_evidence(source, kind, payload)
                except AllocationConflict:
                    self._block(leg, 'conflicting event identity; route retained')
                    raise
        self.wake.set()

    def _timestamp_fresh(self, stamp):
        return _finite(stamp) and -1 <= self.clock() - stamp <= self.state_max_age

    def _state_fresh(self, row):
        return (row[0] == self.mqtt.generation
                and 0 <= self.monotonic() - row[1] <= self.state_max_age
                and self._timestamp_fresh(row[2].get('ts')))

    def _current(self, robot):
        row = self.states.get(robot)
        generation = self.mqtt.generation
        if row is None or self.online.get(robot) != (generation, True) or not self._state_fresh(row):
            return None
        return row[2]

    @staticmethod
    def _at_idle(state, node, expected_order, carrying):
        required = {'status', 'error', 'rejected', 'task', 'last_node', 'order_id', 'edge',
                    'next_node', 'carrying', 'seq', 'released_until'}
        return (isinstance(state, dict) and required.issubset(state)
                and state.get('status') == 'IDLE' and not state.get('error')
                and state.get('rejected') is None and state.get('task') is None
                and state.get('last_node') == node and state.get('order_id') == expected_order
                and state.get('edge') is None and state.get('next_node') is None
                and state.get('carrying') == carrying
                and (state['seq'] is None and state['released_until'] is None if expected_order is None
                     else type(state['seq']) is int and state['seq'] == 1 and state['released_until'] == node))

    def _direction_matches(self, state, node, incoming):
        if not self.manual_transfer or not node.startswith('N'):
            return True
        pose = state.get('pose') if state else None
        if not isinstance(pose,dict) or pose.get('src') not in ('start','node'):
            return False
        heading = self.geometry.heading_at_end(incoming)
        return (node in self.geometry.nodes and _finite(heading) and _finite(pose.get('th'))
                and (pose.get('x'),pose.get('y')) == tuple(round(x,1) for x in self.geometry.nodes[node])
                and (round(heading,1) - pose['th']) % 360 == 0)

    def _register_robots(self):
        parked = self.routes.idle()
        active = {leg['robot'] for leg in self.routes.active()}
        carried = {row['robot_id']: row['product_type'] for row in self.inventory.snapshot()['jobs']
                   if row['state'] == 'carried'}
        for robot, spec in self.robots.items():
            state = self._current(robot)
            if robot in active:
                continue
            if robot in parked:
                row = parked[robot]
                if (not self._at_idle(state, row['node'], row['last_order'], carried.get(robot))
                        or not self._direction_matches(state, row['node'], row['incoming'])
                        or state['robot_session'] != row['session']):
                    self.last_error = 'physical idle state differs from stored parked position; position retained'
                    return False
                continue
            if (not self._at_idle(state, spec['start_node'], None, None)
                    or not self._direction_matches(state, spec['start_node'], spec['incoming_edge'])):
                return False
            if not self.routes.park(robot, state['robot_session'], spec['start_node'], spec['incoming_edge']):
                return False
        return all(robot in self.routes.idle() and self._current(robot) is not None for robot in self.robots)

    def _settle(self):
        parked = self.routes.idle()
        for leg in self.routes.active():
            if leg['state'] == 'blocked':
                continue
            state = self._current(leg['robot'])
            if (leg['generation'] != self.mqtt.generation or state is None
                    or state['robot_session'] != leg['session'] or state.get('error') or state.get('status') == 'ERROR'
                    or self.clock() - leg['created'] > self.leg_timeout):
                self._block(leg, 'physical state/connection expired or changed; route retained')
                continue
            rejected = state.get('rejected') or {}
            if rejected.get('order_id') == leg['order_id']:
                self._block(leg, 'physical robot rejected order')
                continue
            order = leg['order']
            if state.get('order_id') == leg['order_id']:
                if type(state.get('seq')) is not int or state['seq'] != 1 or state.get('released_until') != order['released_until']:
                    self._block(leg, 'physical release changed beyond the reserved order')
                    continue
            else:
                # The robot need not have received the new order yet. It may
                # still report its previously verified parked state; it must
                # never be moving or working under a different order.
                previous = parked.get(leg['robot'])
                carrying = order['action_at_end'].get('product_type') if leg['phase'] == 'place' else None
                if (previous is None or previous['session'] != leg['session']
                        or not self._at_idle(state, previous['node'], previous['last_order'], carrying)):
                    self._block(leg, 'physical state differs from both previous idle and reserved order')
                continue
            if leg['state'] != 'published':
                continue
            if leg['phase'] == 'move':
                if state.get('task') is not None or state.get('carrying') is not None:
                    self._block(leg, 'unexpected load or arm task during empty movement')
                    continue
                self.routes.note_movement(leg, state)
            events = self.routes.evidence(leg, 'event')
            results = self.routes.evidence(leg, 'task')
            if (len(events) > 1 or len(results) > 1 or leg['phase']=='move' and results
                    or events and not self.routes.valid_clearance(leg, events[0])):
                self._block(leg, 'conflicting physical completion evidence')
                continue
            if results and results[0]['result'] != 'done':
                if leg['phase'] != 'observe':
                    self.inventory.record_task_result(leg['robot'], results[0])
                self._block(leg, 'physical shelf action failed', failed=True)
                continue
            expected = leg['order']['action_at_end']['product_type'] if leg['phase'] == 'pick' else None
            if not events or not self._at_idle(state, leg['order']['released_until'], leg['order_id'], expected):
                continue
            if leg['phase'] in ('reposition', 'move'):
                if results:
                    self._block(leg, 'unexpected shelf action during repositioning')
                elif not self._direction_matches(state, order['released_until'], leg['incoming']):
                    self._block(leg, 'arrival heading differs from route')
                elif not self._same_generation(leg):
                    self._block(leg, 'physical connection changed during repositioning')
                else:
                    self.routes.finish(leg['order_id'], events[0], state, None)
                continue
            if not results:
                continue
            task = results[0]
            self.routes.verify_completion(leg['order_id'], events[0], state, task)
            if not self._same_generation(leg):
                self._block(leg, 'physical connection changed before completion')
                continue
            if leg['phase'] == 'observe':
                self._record_verified_shelf(leg, task)
                if not self._same_generation(leg):
                    self._block(leg, 'physical connection changed during observation')
                    continue
                self.routes.finish(leg['order_id'], events[0], state, task)
                self._project_inventory()
                continue
            job = self.inventory.record_task_result(leg['robot'], task)
            if job['state'] != ('carried' if leg['phase'] == 'pick' else 'completed'):
                self._block(leg, 'physical action could not confirm stock change')
                continue
            if not self._same_generation(leg):
                self._block(leg, 'physical connection changed during completion')
                continue
            self.routes.finish(leg['order_id'], events[0], state, task)
            # Keep Unreal's required action-before-inventory message ordering.
            self.twin.confirmed_task(leg['robot'], task)
            self._record_verified_shelf(leg, task)
            self._project_inventory((task['slot_id'],))

    def _record_verified_shelf(self, leg, result):
        body = result.get('shelf_state')
        if not isinstance(body, dict) or body.get('shelf') in self.camera_shelves:
            return
        observation = dict(body, type='shelf_state', event_id=result['event_id'],
                           ts=result['ts'], robot_session=leg['session'], map_id=self.map_ref,
                           order_id=leg['order_id'], phase='after')
        try:
            self.inventory.record_shelf_observation(leg['robot'], observation,
                                                   robot_session=leg['session'], map_id=self.map_ref)
        except ValueError as exc:
            self.last_error = str(exc)

    def _same_generation(self, leg):
        return self.mqtt.ready and self.mqtt.generation == leg['generation'] and self._current(leg['robot']) is not None

    def _choose(self, job, phase, robot_only=None):
        goal = job['source_node' if phase == 'pick' else 'destination_node']
        candidates = []
        busy = {row['robot'] for row in self.routes.active()}
        working = {row['robot_id'] for row in self.inventory.snapshot()['jobs']
                   if row['state'] in ('picking', 'carried', 'placing', 'unknown') and row['job_id'] != job['job_id']}
        for robot, parked in self.routes.idle().items():
            if robot in busy or robot in working or robot_only is not None and robot != robot_only:
                continue
            state = self._current(robot)
            carrying = job['product_type'] if phase == 'place' else None
            capability = 'observe' if phase == 'observe' else 'pick_place'
            if (not self._at_idle(state, parked['node'], parked['last_order'], carrying)
                    or state['robot_session'] != parked['session']
                    or (state.get('task_capabilities') or {}).get(capability) is not True):
                continue
            try:
                route = plan_field_route(self.map, map_ref=self.map_ref, incoming_edge=parked['incoming'],
                                         goal=goal, blocked_resources=self.routes.blocked_resources(robot))
            except (NoFieldRouteError, ValueError):
                continue
            if len(route.nodes) >= 2 and len(set(route.nodes)) == len(route.nodes):
                candidates.append((route.distance_mm, robot, route, parked['session']))
        return min(candidates, key=lambda item: (item[0], item[1])) if candidates else None

    def _prepare(self, job, phase, robot_only=None):
        choice = self._choose(job, phase, robot_only)
        if choice is None:
            return None
        _, robot, route, session = choice
        pickup, delivery = job['job_id'] + '-pick', job['job_id'] + '-place'
        order_id = pickup if phase == 'pick' else delivery
        slot = job['source_slot_id' if phase == 'pick' else 'destination_slot_id']
        action = dict(type=phase, slot_id=slot, product_type=job['product_type'])
        generation = self.mqtt.generation
        try:
            order = self.routes.prepare(job['job_id'], phase, robot, session, generation, route,
                                        action, order_id, self.clock())
        except AllocationConflict:
            return None
        try:
            if phase == 'pick':
                self.inventory.claim_job(job['job_id'], robot, session, pickup, delivery,
                                         allow_held_observation=self.routes.finished_reposition(
                                             job['job_id'], robot=robot, session=session, generation=generation))
            else:
                self.inventory.mark_delivery_dispatched(job['job_id'])
        except ValueError:
            self.routes.cancel_pending(order_id)
            if phase == 'pick' and self.inventory.get_job(job['job_id'])['state'] == 'reserved':
                self.inventory.cancel_reserved(job['job_id'])
            return None
        self.routes.attempt(order_id)
        return robot, order, generation

    def _prepare_observation(self):
        if not self.auto_observe:
            return None
        inventory = self.inventory.snapshot()
        rows, plan = inventory['slots'], inventory['plan']
        if plan and inventory['claims']:
            return None
        by_shelf = {shelf: [row for row in rows if row['shelf_id'] == shelf]
                    for shelf in ('N01', 'N02', 'N03', 'N04', 'N05', 'N06')}
        needed = []
        for product, shelf in PRODUCT_SHELVES.items():
            destination = by_shelf[shelf]
            customer = next((row for row in by_shelf['N06'] if row['slot_id'] == SHIPPING_SLOTS[product]), None)
            if plan and (not plan['customer'][product] or not any(plan['on_hand'][product])):
                customer = None
            needs_stock = not plan or sum(n > 0 for n in plan['on_hand'][product]) < plan['targets'][product]
            if (needs_stock and any(row['fresh'] and row['product_type'] == product and row['state'] == 'occupied'
                    and row['claimed_by'] is None for row in by_shelf['N01'])
                    or customer and customer['fresh'] and customer['state'] == 'empty'):
                if any(row['state'] == 'unknown' for row in destination):
                    needed.append(shelf)
            if (customer and customer['state'] == 'unknown' and any(row['fresh'] and row['state'] == 'occupied'
                    and row['product_type'] == product and row['claimed_by'] is None for row in destination)):
                needed.append('N06')
            if (needs_stock and any(row['fresh'] and row['state'] == 'empty' and row['claimed_by'] is None for row in destination)
                    and any(row['state'] == 'unknown' for row in by_shelf['N01'])):
                needed.append('N01')
        for shelf in dict.fromkeys(needed):
            if shelf in self.camera_shelves or self.monotonic() - self.observation_attempts.get(shelf, -1e9) < 15:
                continue
            if any(leg['phase'] == 'observe' and leg['order']['action_at_end']['shelf'] == shelf for leg in self.routes.active()):
                continue
            observe_id = 'observe-' + uuid.uuid4().hex
            choice = self._choose({'job_id': observe_id, 'destination_node': 'D' + shelf[1:]}, 'observe')
            if choice is None:
                continue
            _, robot, route, session = choice
            generation = self.mqtt.generation
            try:
                order = self.routes.prepare(observe_id, 'observe', robot, session, generation, route,
                                            {'type': 'observe', 'shelf': shelf}, observe_id, self.clock())
            except AllocationConflict:
                continue
            self.observation_attempts[shelf] = self.monotonic()
            self.routes.attempt(observe_id)
            return robot, order, generation
        return None

    def _prepare_reposition(self, job):
        """Leave a source spur after observing it; the existing robot needs a moving order."""
        if self.routes.finished_reposition(job['job_id']):
            return None
        try:
            self.inventory.verify_pickup_claim(job['job_id'])
        except ValueError:
            return None
        for robot, parked in self.routes.idle().items():
            if parked['node'] != job['source_node']:
                continue
            choice = self._choose(dict(job, destination_node=self.robots[robot]['parking_node']), 'reposition', robot)
            if choice is None:
                continue
            _, robot, route, session = choice
            generation = self.mqtt.generation
            order_id = job['job_id'] + '-reposition'
            try:
                order = self.routes.prepare(job['job_id'], 'reposition', robot, session, generation, route,
                                            {'type': 'none'}, order_id, self.clock())
            except AllocationConflict:
                continue
            self.routes.attempt(order_id)
            return robot, order, generation
        return None

    def _publication(self, command, *, authorized=None):
        robot, order, generation = command
        def still_ready():
            with self.lock:
                leg = self.routes.leg(order['order_id'])
                parked = self.routes.idle().get(robot)
                state = self._current(robot)
                if leg is None:
                    return False
                if authorized is not None and not authorized():
                    return False
                carrying = order['action_at_end'].get('product_type') if leg['phase'] == 'place' else None
                capability = 'observe' if leg['phase'] == 'observe' else 'pick_place'
                if not (self.dispatch_enabled and not self.stopped.is_set() and leg['state'] == 'uncertain'
                        and parked and self.mqtt.generation == generation
                        and self._at_idle(state, parked['node'], parked['last_order'], carrying)
                        and state['robot_session'] == leg['session']
                        and self._direction_matches(state, parked['node'], parked['incoming'])
                        and (leg['phase'] == 'move' or (state.get('task_capabilities') or {}).get(capability) is True)
                        and (not self.manual_transfer or state.get('hold_ready') is True and self._register_robots())):
                    return False
                # Camera or shelf evidence can change while the fresh MQTT
                # publisher is connecting. Recheck the exact physical claims
                # under the same enqueue fence as the robot position.
                try:
                    if leg['phase'] == 'pick':
                        self.inventory.verify_pickup_claim(leg['job_id'], robot_id=robot,
                            robot_session=leg['session'], order_id=leg['order_id'],
                            allow_held_observation=self.routes.finished_reposition(leg['job_id'],
                                robot=robot, session=leg['session'], generation=generation))
                    elif leg['phase'] == 'place':
                        self.inventory.verify_delivery_claim(leg['job_id'], robot, leg['session'], leg['order_id'])
                        if self.manual_transfer:
                            self.inventory.verify_fresh_destination(leg['job_id'])
                    elif leg['phase'] == 'reposition':
                        self.inventory.verify_pickup_claim(leg['job_id'])
                except ValueError as exc:
                    self.last_error = str(exc)
                    return False
                return True
        try:
            result = self.mqtt.publish_order(robot, order, expected_generation=generation, can_publish=still_ready,
                                             publish_guard=lambda: self.lock)
            with self.lock:
                leg = self.routes.leg(order['order_id'])
                if (result.get('broker_acked') is not True or result.get('generation') != generation
                        or self.mqtt.generation != generation or not self.mqtt.ready
                        or self._current(robot) is None or leg['state'] != 'uncertain'):
                    raise AllocationConflict('physical generation changed while waiting for PUBACK')
                self.routes.acknowledged(order['order_id'])
                return True
        except Exception:
            with self.lock:
                self._block(self.routes.leg(order['order_id']), 'physical order delivery outcome uncertain')
            return False

    def tick(self):
        command = None
        with self.lock:
            if not self.mqtt.ready:
                return
            for robot, row in tuple(self.states.items()):
                if not self._state_fresh(row):
                    status = 'offline' if self.online.get(robot) == (row[0], False) else 'stale'
                    self._invalidate_robot(robot, 'physical state expired; route retained', status=status)
            self._settle()
            self._project_inventory()
            if (not self.dispatch_enabled or not self._register_robots()
                    or any(leg['state'] == 'blocked' for leg in self.routes.active())):
                return
            for job in self.inventory.snapshot()['jobs']:
                if self.manual_transfer and job['job_id']!=self.manual_job:
                    continue
                if job['state'] == 'carried':
                    if self.manual_transfer:
                        try:
                            self.inventory.verify_fresh_destination(job['job_id'])
                        except ValueError:
                            self.inventory.mark_unknown(job['job_id'],'destination no longer confirmed empty')
                            return
                    command = self._prepare(job, 'place', job['robot_id'])
                    if self.manual_transfer and not command:
                        self.inventory.mark_unknown(job['job_id'],'delivery route unavailable')
                        return
                    if command:
                        break
            if not command and not self.manual_transfer:
                pending = self.inventory.pending_jobs()
                active_repositions = {leg['job_id'] for leg in self.routes.active() if leg['phase'] == 'reposition'}
                for job in pending:
                    if job['job_id'] in active_repositions:
                        continue
                    try:
                        self.inventory.verify_pickup_claim(job['job_id'],
                            allow_held_observation=self.routes.finished_reposition(job['job_id']))
                    except ValueError:
                        # Unassigned pairs have no pickup publication attempt.
                        # Expired/contradictory claims must not prevent further
                        # shelf observation or block all subsequent jobs.
                        self.inventory.cancel_reserved(job['job_id'])
                pending = self.inventory.pending_jobs()
                if not pending:
                    # Customer vacancies have priority over upstream sorting.
                    for product in PRODUCT_SHELVES:
                        job = self.inventory.plan_shipment(product)
                        if job is not None:
                            pending = [job]
                            break
                    if not pending:
                        job = self.inventory.plan_replenishment(threshold=self.target)
                        pending = [job] if job is not None else []
                for job in pending:
                    if job['job_id'] in active_repositions:
                        continue
                    command = self._prepare(job, 'pick')
                    if command:
                        break
                    if self.inventory.get_job(job['job_id'])['state'] == 'reserved':
                        command = self._prepare_reposition(job)
                        if command:
                            break
                if not command and not self.inventory.pending_jobs():
                    command = self._prepare_observation()
        if command:
            self._publication(command)

    def _worker(self):
        last_sample = None
        while not self.stopped.is_set():
            self.wake.wait(0.2)
            self.wake.clear()
            if self.stopped.is_set():
                break
            try:
                self.tick()
                if self.practice_camera:
                    frame = self.practice_camera()
                    if frame and frame.get('mode') == 'products' and frame['state'] == 'live':
                        second = int(frame['captured_at'])
                        if second != last_sample:
                            self.inventory.record_practice(frame['captured_at'], frame['counts'])
                            last_sample = second
            except Exception as exc:
                LOG.exception('live control failed; stopping new orders')
                with self.lock:
                    self.last_error = type(exc).__name__
                    self.dispatch_enabled = False
                    for leg in self.routes.active():
                        self._block(leg, 'live runtime failed; route retained')

    def configure_plan(self, **values):
        with self.lock:
            if self.manual_transfer or self.routes.active():
                raise PlanConflict('robot route is active')
            return self.inventory.configure_plan(**values)

    def snapshot(self):
        with self.lock:
            return dict(dispatch_enabled=self.dispatch_enabled, stock_target=self.target, mqtt=self.mqtt.snapshot(),
                        manual_transfer=self.manual_transfer,
                        source=self.operation_logs.source,
                        last_error=self.last_error, map_id=self.map_ref,
                        robots={r: self._current(r) for r in self.robots},
                        routes=self.routes.active(), inventory=self.inventory.snapshot())
