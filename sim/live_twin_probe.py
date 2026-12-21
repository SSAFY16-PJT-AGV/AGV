"""Headless validation of the real server's native Unreal WebSocket wire feed.

For each configured replenishment/sorting demonstration, mirror UE's slot-specific
grab and place behavior, then verify the server's authoritative inventory deltas.
No WebSocket commands are sent, and only literal local addresses are allowed.
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from websockets.sync.client import connect


SCENARIOS = {
    'customer-replenishment': dict(source=('SHELF_MILK', 0), destination=('SHELF_CUSTOMER', 0),
                                   product='Milk', pickup_node='D02', delivery_node='D06'),
    'warehouse-sort': dict(source=('SHELF_INPUT', 1), destination=('SHELF_TISSUE', 0),
                           product='Tissue', pickup_node='D01', delivery_node='D03'),
    'warehouse-milk': dict(source=('SHELF_INPUT', 0), destination=('SHELF_MILK', 0),
                           product='Milk', pickup_node='D01', delivery_node='D02'),
}
PRODUCTS = frozenset(('Milk', 'Tissue', 'Egg', 'Juice'))
SHELVES = frozenset(('SHELF_INPUT', 'SHELF_MILK', 'SHELF_TISSUE', 'SHELF_EGG', 'SHELF_JUICE', 'SHELF_CUSTOMER'))
ROBOTS = frozenset(('AGV_01', 'AGV_02'))
MAX_WIRE_BYTES = 64 * 1024
ROOT = Path(__file__).resolve().parents[1]


class ProbeError(ValueError):
    """A native message violated the expected physical replenishment scenario."""


def _number(value, low, high):
    return type(value) in (float, int) and low <= value <= high and math.isfinite(value)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProbeError('duplicate JSON field')
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ProbeError('nonfinite JSON number')


def _decode(raw):
    if not isinstance(raw, str) or len(raw.encode('utf-8')) > MAX_WIRE_BYTES:
        raise ProbeError('expected a bounded UTF-8 WebSocket text message')
    try:
        result = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    except (TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise ProbeError('invalid WebSocket JSON') from exc
    if (not isinstance(result, dict) or not isinstance(result.get('type'), str)
            or not isinstance(result.get('data'), dict)
            or result.get('schema_version', '1.0') != '1.0'):
        raise ProbeError('unsupported native Unreal message envelope')
    return result


def _slot(data):
    shelf, index = data.get('shelf_id'), data.get('slot_index')
    if not isinstance(shelf, str) or shelf not in SHELVES or type(index) is not int or not 0 <= index < 4:
        raise ProbeError('invalid Unreal shelf/slot')
    return shelf, index


def _label(slot):
    return f'{slot[0]}:{slot[1]}'


def local_url(value):
    """Reject DNS names, remote endpoints, credentials, query and fragments."""
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (parsed.scheme != 'ws' or parsed.hostname not in ('127.0.0.1', '::1')
                or parsed.username is not None or parsed.password is not None
                or port is None or not 1 <= port <= 65535
                or parsed.path != '/ws/digital-twin' or parsed.query or parsed.fragment):
            raise ValueError('not the expected loopback digital-twin endpoint')
    except (AttributeError, TypeError, ValueError) as exc:
        raise ProbeError('URL must be ws://127.0.0.1:PORT/ws/digital-twin or its literal IPv6 loopback equivalent') from exc
    return value


class LiveTwinProbe:
    """A deliberately small mirror of AGV robot and shelf display state."""
    def __init__(self, agv_id='AGV_01', scenario='customer-replenishment'):
        if agv_id not in ROBOTS:
            raise ValueError('unknown target Unreal AGV')
        if scenario not in SCENARIOS:
            raise ValueError('unknown native replenishment scenario')
        self.agv_id = agv_id
        self.scenario = scenario
        spec = SCENARIOS[scenario]
        self.source, self.destination, self.product = spec['source'], spec['destination'], spec['product']
        self.pickup_node, self.delivery_node = spec['pickup_node'], spec['delivery_node']
        data = json.loads((ROOT / 'maps/twin/warehouse_01.json').read_text(encoding='utf-8'))
        self.map = {node['id']: (node['x'], node['y']) for node in data['nodes']}
        self.slots = {}
        self.carrying = {robot: None for robot in ROBOTS}
        self.state = {}
        self.visited_nodes = []
        self.message_counts = dict.fromkeys(('robot.state', 'shelf.inventory', 'robot.action'), 0)
        self.actions = []
        self.source_initial = False
        self.destination_initial = False
        self.grab_delta = False
        self.place_delta = False
        self.moving_samples = 0
        self.state_samples = 0
        self.unavailable_samples = 0

    @property
    def stage(self):
        return len(self.actions)

    def accept(self, raw):
        message = _decode(raw)
        kind, data = message['type'], message['data']
        if kind not in self.message_counts:
            raise ProbeError(f'unexpected native message type: {kind}')
        self.message_counts[kind] += 1
        if kind == 'robot.state':
            self._state(data)
        elif kind == 'shelf.inventory':
            self._inventory(data)
        else:
            self._action(data)

    def _state(self, data):
        agv, node, status = data.get('agv_id'), data.get('current_node'), data.get('status')
        if data.get('position_valid') is False:
            if (not isinstance(agv, str) or agv not in ROBOTS or node not in ('', None)
                    or status not in ('offline', 'stale', 'error', 'unknown')
                    or any(data.get(key) is not None for key in ('x', 'y', 'yaw', 'battery', 'carrying'))
                    or data.get('battery_known') is not False):
                raise ProbeError('invalid native status-only robot.state')
            self.state[agv] = dict(data)
            if agv == self.agv_id:
                self.state_samples += 1
                self.unavailable_samples += 1
            return
        if (not isinstance(agv, str) or agv not in ROBOTS or not isinstance(node, str) or node not in self.map
                or status not in ('idle', 'moving', 'waiting', 'working', 'error')
                or not _number(data.get('x'), -1000, 1000) or not _number(data.get('y'), -1000, 1000)
                or (data.get('yaw') is not None and not _number(data['yaw'], -3600, 3600))):
            raise ProbeError('invalid native robot.state position or status')
        battery = data.get('battery')
        if (battery is not None and not _number(battery, 0, 100)
                or 'battery_known' in data and data['battery_known'] is not (battery is not None)):
            raise ProbeError('invalid native battery value')
        carrying = data.get('carrying')
        if carrying is not None and (not isinstance(carrying, str) or carrying not in PRODUCTS):
            raise ProbeError('invalid robot carrying telemetry')
        if status in ('idle', 'working') and node in (self.pickup_node, self.delivery_node):
            x, y = self.map[node]
            if abs(data['x'] - x) > 1e-6 or abs(data['y'] - y) > 1e-6:
                raise ProbeError('stopped shelf position does not match the Unreal map')
        self.state[agv] = dict(data)
        if agv == self.agv_id:
            self.state_samples += 1
            self.moving_samples += int(status == 'moving')
            if not self.visited_nodes or self.visited_nodes[-1] != node:
                self.visited_nodes.append(node)

    def _inventory(self, data):
        key = _slot(data)
        occupied, product = data.get('occupied'), data.get('product_type')
        if type(occupied) is not bool or (occupied and (not isinstance(product, str) or product not in PRODUCTS)):
            raise ProbeError('invalid shelf.inventory product/occupancy')
        if not occupied and product is not None:
            raise ProbeError('empty slot must not contain a product')
        if key == self.source:
            if self.stage == 0:
                if self.source_initial and self.slots.get(key) == self.product and product != self.product:
                    raise ProbeError('source inventory changed before confirmed robot.action grab')
                self.source_initial |= occupied and product == self.product
            elif occupied:
                raise ProbeError('source stock contradicts the confirmed grab')
            else:
                self.grab_delta = True
        if key == self.destination:
            if self.stage < 2:
                if self.destination_initial and occupied:
                    raise ProbeError('destination inventory changed before confirmed robot.action place')
                self.destination_initial |= not occupied
            elif not occupied or product != self.product:
                raise ProbeError('destination slot contradicts the confirmed place')
            else:
                self.place_delta = True
        self.slots[key] = product if occupied else None

    def _action(self, data):
        key = _slot(data)
        agv, action, product = data.get('agv_id'), data.get('action'), data.get('product_type')
        if agv != self.agv_id or data.get('result') != 'success' or product != self.product:
            raise ProbeError(f'unexpected AGV, unsuccessful action, or wrong {self.product} product')
        identifiers = {name: data.get(name) for name in ('event_id', 'order_id')}
        if any(not isinstance(value, str) or not value for value in identifiers.values()):
            raise ProbeError('action must carry an actual correlated event/order identity')
        if any(prior['event_id'] == identifiers['event_id'] or prior['order_id'] == identifiers['order_id']
               for prior in self.actions):
            raise ProbeError('duplicate action event/order identity')
        if self.stage == 0 and action == 'grab' and key == self.source:
            if (not self.source_initial or not self.destination_initial or self.slots.get(key) != self.product
                    or self.slots.get(self.destination, self.product) is not None or self.carrying[agv] is not None):
                raise ProbeError(f'grab requires initially observed {self.product}, vacant destination slot and empty gripper')
            self.slots[key] = None
            self.carrying[agv] = self.product
        elif self.stage == 1 and action == 'place' and key == self.destination:
            if (not self.grab_delta or self.carrying[agv] != self.product
                    or self.slots.get(key, self.product) is not None):
                raise ProbeError(f'place requires confirmed source removal, held {self.product} and vacant destination slot')
            self.slots[key] = self.product
            self.carrying[agv] = None
        else:
            raise ProbeError('unexpected action sequence; expected one grab followed by one place')
        self.actions.append(dict(agv_id=agv, action=action, shelf_id=key[0], slot_index=key[1],
                                 product_type=product, wire_index=sum(self.message_counts.values()), **identifiers))

    @property
    def complete(self):
        last = self.state.get(self.agv_id, {})
        return (self.stage == 2 and self.source_initial and self.destination_initial and self.grab_delta
                and self.place_delta and self.slots.get(self.source, self.product) is None
                and self.slots.get(self.destination) == self.product and self.carrying[self.agv_id] is None
                and self.pickup_node in self.visited_nodes and last.get('current_node') == self.delivery_node
                and last.get('status') == 'idle' and last.get('carrying') is None)

    def summary(self):
        slots = {_label(key): {'known': key in self.slots,
                              'occupied': self.slots[key] is not None if key in self.slots else None,
                              'product_type': self.slots.get(key)} for key in (self.source, self.destination)}
        initial = {'source_product_observed': self.source_initial, 'destination_vacant': self.destination_initial}
        if self.scenario == 'customer-replenishment':
            initial.update(source_milk=self.source_initial, customer_vacant=self.destination_initial)
        return dict(status='passed' if self.complete else 'failed', scope='headless_native_websocket_probe',
                    scenario=self.scenario, product_type=self.product, agv_id=self.agv_id,
                    message_counts=dict(self.message_counts), actions=list(self.actions), initial_inventory=initial,
                    confirmed_inventory_deltas={'grab': self.grab_delta, 'place': self.place_delta},
                    final_slots=slots, carrying=self.carrying[self.agv_id], visited_nodes=list(self.visited_nodes),
                    robot_state_samples=self.state_samples, moving_state_samples=self.moving_samples,
                    unavailable_state_samples=self.unavailable_samples,
                    last_robot_state=self.state.get(self.agv_id))


def run_probe(probe, url, *, timeout, ready_file=None, unreal_token=None):
    url = local_url(url)
    if not _number(timeout, .01, 3600):
        raise ValueError('timeout must be between 0.01 and 3600 seconds')
    token = os.getenv('AGV_OBSERVATION_API_TOKEN')
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    origin = None
    if unreal_token is not None:
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', unreal_token):
            raise ProbeError('invalid isolated Unreal authentication token')
        headers['X-AGV-Twin-Token'] = unreal_token
        origin = 'http://127.0.0.1'
    deadline = time.monotonic() + timeout
    with connect(url, proxy=None, origin=origin, additional_headers=headers, max_size=MAX_WIRE_BYTES,
                 open_timeout=min(10, timeout), close_timeout=1) as socket:
        if ready_file is not None:
            Path(ready_file).write_text(str(os.getpid()), encoding='ascii')
        while not probe.complete:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProbeError(f'timed out waiting for confirmed {probe.product} pickup, delivery and final state')
            try:
                message = socket.recv(timeout=remaining)
            except TimeoutError as exc:
                raise ProbeError('timed out waiting for native WebSocket messages') from exc
            probe.accept(message)
        # Catch immediate duplicate/crossed stock changes before closing.
        grace = min(deadline, time.monotonic() + .25)
        while time.monotonic() < grace:
            try:
                message = socket.recv(timeout=max(0, grace - time.monotonic()))
            except TimeoutError:
                break
            probe.accept(message)
        if not probe.complete:
            raise ProbeError('final WebSocket state changed before scenario completion')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='ws://127.0.0.1:8000/ws/digital-twin')
    parser.add_argument('--agv-id', choices=sorted(ROBOTS), default='AGV_01')
    parser.add_argument('--scenario', choices=sorted(SCENARIOS), default='customer-replenishment')
    parser.add_argument('--timeout', type=float, default=180)
    parser.add_argument('--out', type=Path, required=True, help='structured summary JSON file')
    parser.add_argument('--ready-file', type=Path, help='write this client PID after successful WebSocket handshake')
    parser.add_argument('--unreal-origin', action='store_true', help='send native test-client origin and token headers')
    args = parser.parse_args(argv)
    if args.ready_file is not None and args.ready_file.resolve() == args.out.resolve():
        parser.error('ready-file and summary file must be different')
    probe = LiveTwinProbe(args.agv_id, args.scenario)
    start = time.monotonic()
    error = None
    try:
        token = os.getenv('AGV_TWIN_UNREAL_TOKEN', '') if args.unreal_origin else None
        run_probe(probe, args.url, timeout=args.timeout, ready_file=args.ready_file, unreal_token=token)
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
    summary = probe.summary()
    if error is not None:
        summary.update(status='failed', error=error)
    summary['duration_seconds'] = round(time.monotonic() - start, 3)
    payload = json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2)
    temp = args.out.with_name(args.out.name + '.tmp')
    temp.write_text(payload + '\n', encoding='utf-8')
    temp.replace(args.out)
    print(payload, flush=True)
    return 0 if summary['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
