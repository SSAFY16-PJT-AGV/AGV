"""Offline-only physical protocol rehearsal. No publisher or MQTT dependency."""
import copy
import json
from pathlib import Path
import time

from agv.link.orders import OrderBook
from server.field_map_planner import plan_field_route
from server.field_robot_contract import validate_field_robot_order
from server.physical_task_inbox import MAP, ROBOTS
from server.physical_mqtt_transport import PhysicalMqttTransport
from server.route_occurrence import plan_occurrence_segment

DEST = {'milk': 2, 'tissue': 3, 'egg': 4, 'juice': 5}


class PhysicalDispatch:
    def __init__(self, store, *, enabled=False, clock=time.monotonic):
        self.store, self.enabled, self.clock = store, enabled, clock
        self._leases = {}
        self.outbox = []
        self._transport = PhysicalMqttTransport(store.inbox, self._mock_proof, self._record, enabled=enabled)
        self._map = json.loads((Path(__file__).parent / 'examples/mat_ssafy_v3.json').read_bytes())

    def _mock_proof(self, robot, oid):
        lease = self._leases.get(robot)
        if not lease or not 0 <= self.clock() - lease[4] <= 1:
            return None
        return (lease[1], 1, True, True, self.store.status(oid) == 'pending')

    def _record(self, robot, order, generation):
        self.outbox.append((robot, order))
        return True

    def authorize(self, robot, session, request, *, authenticated, executor_ready,
                  measured_wait, occupied, incoming, received, map_id):
        """Inject mock evidence locally. No network request can set this proof."""
        if (self.enabled is not True or robot not in ROBOTS or map_id != MAP
                or not all(isinstance(v, str) and 0 < len(v.strip()) <= len(v) <= 128
                           for v in (session, request, incoming))
                or not all(v is True for v in (authenticated, executor_ready, measured_wait, occupied))
                or type(received) not in (float, int) or not 0 <= self.clock() - received <= 1):
            raise ValueError('unverified or stale mock state')
        with self.store.lock:
            prior = self.store.inbox.active.get(robot)
            if prior and prior[0] != session:
                self.disconnect(robot)
            lease = object()
            self._leases[robot] = (lease, session, request, incoming, received)
            return lease

    def disconnect(self, robot):
        with self.store.lock:
            self._leases.pop(robot, None)
            self.store.hold(robot)

    def _resources(self, order, incoming):
        validate_field_robot_order(order)
        OrderBook(MAP).check(order)
        act = order['action_at_end']
        op, sid, item = act['type'], act['slot_id'], act['item']
        shelf = 1 if op == 'load' else DEST[item]
        if (op not in ('load', 'unload') or item not in DEST or type(sid) is not int or
                type(act['slot']) is not int or (sid - 1) // 4 + 1 != shelf or
                act['slot'] != (sid - 1) % 4 + 1 or act['shelf'] != 'N%02d' % shelf or
                set(act) != {'type', 'slot_id', 'slot', 'shelf', 'item'}):
            raise ValueError('invalid shelf operation')
        goal = 'D%02d' % shelf
        route = plan_field_route(self._map, map_ref=MAP, incoming_edge=incoming, goal=goal)
        segment = plan_occurrence_segment(self._map, order['nodes'], 0)
        if (tuple(order['nodes']) != route.nodes or segment.released_until != goal
                or order['released_until'] != goal or segment.end_index != len(route.nodes) - 1):
            raise ValueError('only one complete checked segment is supported')
        return segment.resources

    def submit(self, robot_id, session, order, lease):
        with self.store.lock:
            proof = self._leases.get(robot_id)
            if (self.enabled is not True or not proof or proof[0] is not lease or proof[1] != session
                    or not 0 <= self.clock() - proof[4] <= 1):
                return 'blocked'
            try:
                order = copy.deepcopy(order)
                resources = self._resources(order, proof[3])
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
                return 'blocked'
            if not self.store.reserve(robot_id, session, proof[2], order, resources):
                return 'blocked'
            try:
                self.store.inbox.bind(robot_id, session, order['order_id'])
                result = self._transport.send_once(robot_id, session, order)
            except Exception:
                result = 'uncertain'
            self._leases.pop(robot_id, None)
            if result != 'pending':
                self.disconnect(robot_id)
                return 'uncertain'
            return 'pending'
