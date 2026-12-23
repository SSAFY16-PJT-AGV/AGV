"""Attended dispatch on temporary journals, with no network, UI or hardware."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Request
from pydantic import ValidationError

from agv.link.segments import SegmentRules
from server import manual_transfer as api
from server.live_runtime import LiveRuntime


ONE, TWO = 'physical-1', 'physical-2'
WEB = 'test-unified-operator-' * 2
MAP = json.loads((Path(__file__).resolve().parents[2] / 'maps/mat_ssafy_v3.json').read_bytes())
START = {
    ONE: dict(start_node='N07', incoming_edge='E11', twin_id='AGV_01'),
    TWO: dict(start_node='N06', incoming_edge='E6', twin_id='AGV_02'),
}


class MemoryTransport:
    ready = True
    generation = 1
    before_order = None
    fail_order = False
    fail_hold = False

    def __init__(self, robots, cameras, **kwargs):
        self.orders, self.holds = [], []

    def publish_order(self, robot, order, *, expected_generation, can_publish, publish_guard):
        if self.before_order:
            self.before_order()
        with publish_guard():
            if self.generation != expected_generation or not can_publish():
                raise RuntimeError('no longer authorized')
            self.orders.append((robot, order))
            if self.fail_order:
                raise OSError('no acknowledgement')
        return dict(broker_acked=True, generation=self.generation)

    def publish_hold(self, robot, body, *, expected_generation, can_publish, publish_guard):
        with publish_guard():
            if self.generation != expected_generation or not can_publish():
                raise RuntimeError('stale stop')
            self.holds.append((robot, body))
            if self.fail_hold:
                raise OSError('no acknowledgement')
        return dict(broker_acked=True, generation=self.generation)

    def stop(self):
        pass


class UnifiedConsoleTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'socket.getaddrinfo', 'subprocess.Popen', 'webbrowser.open'):
            self.enterContext(patch(target, side_effect=AssertionError('offline only')))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('AGV_LIVE_DEMO', None)
        os.environ.pop('AGV_OBSERVATION_API_TOKEN', None)
        self.now = 1797872400.

    def fleet(self, robots=(ONE, TWO), *, arm=False):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.rt = LiveRuntime(folder/'routes.db', folder/'inventory.db', MAP,
                              {r: START[r] for r in robots}, {'N01': 'inbound', 'N02': 'stock'},
                              dispatch_enabled=True, manual_transfer=True, auto_observe=False,
                              clock=lambda: self.now, monotonic=lambda: self.now,
                              transport_factory=MemoryTransport)
        self.addCleanup(self.rt.stop)
        self.bus = self.rt.mqtt
        self.web = NS(live_runtime=self.rt, transfer_secret=WEB, twin_peers={1})
        for robot in robots:
            self.rt.on_message('conn', robot, 'online', self.bus.generation)
            self.idle(robot, arm=arm)
        self.rt.tick()
        self.assertFalse(self.bus.orders)

    def report(self, robot, **changes):
        self.now += .02
        prev = self.rt.states.get(robot)
        row = dict(prev[2]) if prev else {}
        row.update(ts=self.now, **changes)
        self.rt.on_message('state', robot, row, self.bus.generation)

    def idle(self, robot, order=None, *, arm=False, carrying=None):
        entry = START[robot]['incoming_edge']
        node = START[robot]['start_node']
        if order:
            node, entry = order['released_until'], self.rt.routes.leg(order['order_id'])['incoming']
        x, y = self.rt.geometry.nodes[node]
        pose = dict(x=x, y=y, th=round(self.rt.geometry.heading_at_end(entry), 1),
                    src='node' if order else 'start')
        self.report(robot, map_id=self.rt.map_ref, robot_session='fixture-' + robot,
                    last_node=node, status='IDLE', pose=pose, progress=None, edge=None, next_node=None,
                    order_id=order and order['order_id'], seq=1 if order else None,
                    released_until=node if order else None, task=None, carrying=carrying, error=None,
                    rejected=None, hold_ready=True, task_capabilities=dict(observe=arm, pick_place=arm))

    def shelves(self):
        for node, camera, first in [('N01', 'inbound', 1), ('N02', 'stock', 5)]:
            slots = [dict(slot_id=i, state='empty', product_type=None, marker_id=None)
                     for i in range(first, first+4)]
            if node == 'N01':
                slots[0].update(state='occupied', product_type='milk', marker_id=30)
            self.rt.on_message('vision', node, dict(camera_id=camera, capture_id='fixture-' + node,
                               shelf_id=node, captured_at=self.now, slots=slots), self.bus.generation)

    def request(self, name, body=None, *, secret=WEB, origin='http://127.0.0.1:8790',
                host='127.0.0.1:8790', client='127.0.0.1', content='application/json', extra=()):
        headers = [('host', host), ('origin', origin), ('content-type', content), ('x-field-session', secret)]
        request = Request(dict(app=NS(state=self.web), type='http', scheme='http',
                               method='GET' if name == 'state' else 'POST', path='/control/transfer/'+name,
                               client=(client, 2518), headers=[(k.encode(), v.encode())
                               for k, v in headers+list(extra) if v is not None]))
        endpoint = getattr(api, name)
        response = endpoint(request) if name in ('state', 'viewer') else endpoint(request, body)
        self.assertNotIn(WEB.encode(), response.body)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        return json.loads(response.body)

    def reject(self, code, name, body, **options):
        with self.assertRaises(HTTPException) as error:
            self.request(name, body, **options)
        self.assertEqual(error.exception.status_code, code, error.exception.detail)
        return error.exception.detail

    def test_reopen_viewer_only_reuses_current_session_and_never_sends_robot_orders(self):
        from field02.transfer_session import SessionViewer
        from server.tools.field_session import WEB as port
        self.fleet((ONE,))
        self.web.session_viewer = owner = SessionViewer('test-only-token')
        with patch('field02.transfer_session.field.viewer') as launch, \
                patch('field02.transfer_session.pi_control.stop') as stop:
            self.reject(409, 'viewer', None)
            self.web.twin_peers.clear()
            self.reject(403, 'viewer', None, secret='other')
            self.assertFalse(self.request('state',secret='other')['reopen_viewer'])
            self.assertTrue(self.request('state')['reopen_viewer'])
            launch.return_value.poll.return_value = None
            self.assertTrue(self.request('viewer')['started'])
            self.reject(409, 'viewer', None)
            self.assertFalse(self.request('state')['reopen_viewer'])
            launch.assert_called_once_with(port, 'test-only-token', True)
            launch.return_value.poll.return_value = 0
            self.assertTrue(self.request('state')['reopen_viewer'])
            self.assertTrue(self.request('viewer')['started'])
            self.assertEqual(launch.call_count, 2)
            launch.return_value.poll.return_value = None
            owner.close()
            stop.assert_called_once_with(launch.return_value)
            self.reject(409, 'viewer', None)
            self.assertFalse(self.bus.orders or self.bus.holds)

    def preview(self, robot, command):
        instruction = api.Instruction(robot=robot, command=command)
        plan = self.request('preview', instruction)
        self.assertEqual(plan['expires_in'], 60)
        return plan, api.Transfer(robot=robot, command=command, ticket=plan['ticket'], confirmed=True)

    def finish(self, robot, order):
        path = order['nodes']
        self.report(robot, order_id=order['order_id'], seq=1, status='MOVING', released_until=path[-1],
                    pose=None, last_node=path[0], next_node=path[1], edge=path[:2], progress=.35)
        self.rt.tick()
        self.idle(robot, order)
        self.rt.tick()
        self.assertEqual(self.rt.routes.leg(order['order_id'])['state'], 'published')
        self.assertTrue(self.rt.routes.list_occupancy())
        event = dict(type='rear_clear', order_id=order['order_id'], seq=1,
                     event_id=order['order_id']+'-stopped', map_id=order['map_id'],
                     robot_session='fixture-'+robot, stopped_at=path[-1],
                     cleared_resources=SegmentRules(MAP).cleared(path, 0, len(path)-1))
        self.rt.on_message('event', robot, event, self.bus.generation)
        self.rt.tick()
        self.assertFalse(self.rt.routes.active())
        self.assertEqual(self.rt.routes.idle()[robot]['node'], path[-1])

    def test_two_robots_move_serially_and_reissue_only_after_confirmed_stop(self):
        self.fleet()
        fleet = self.request('state')['fleet']
        self.assertEqual([(r['robot'], r['name']) for r in fleet], [(ONE, 'AGV_01'), (TWO, 'AGV_02')])
        self.assertTrue(all(r['move'] and not r['transfer'] for r in fleet))
        for index, (robot, goal) in enumerate(((ONE, 'N01'), (TWO, 'N03'), (TWO, 'N02')), 1):
            plan, body = self.preview(robot, '이동 '+goal)
            self.assertEqual(len(self.bus.orders), index - 1)
            snapshot = self.request('command', body)
            self.assertFalse(any(r['move'] or r['transfer'] for r in snapshot['fleet']))
            owner, order = self.bus.orders[-1]
            self.assertEqual((owner, order['nodes'], order['released_until']), (robot, plan['paths'][0], goal))
            self.assertEqual(order['action_at_end'], {'type': 'none'})
            self.reject(409, 'preview', api.Instruction(robot=TWO if robot == ONE else ONE, command='이동 N04'))
            self.reject(409, 'command', body)
            self.finish(robot, order)
            self.reject(409, 'command', body)
            self.reject(409, 'hold', api.Hold(robot=robot, order_id=order['order_id']))
            self.assertEqual(len(self.bus.orders), index)
        logs = self.rt.operation_logs.query()['logs']
        self.assertEqual([(r['agv_id'], r['current_node']) for r in logs if r['event_type'] == 'ARRIVAL'],
                         [('AGV_01', 'N01'), ('AGV_02', 'N03'), ('AGV_02', 'N02')])
        self.assertFalse(self.rt.inventory.snapshot()['jobs'])

    def test_parked_vehicle_prevents_targeting_its_node_or_crossing_it(self):
        self.fleet()
        for robot, other in ((ONE, TWO), (TWO, ONE)):
            parked = START[other]['start_node']
            self.reject(409, 'preview', api.Instruction(robot=robot, command=parked))
            self.reject(409, 'preview', api.Instruction(robot=robot, command=START[robot]['start_node']))
            plan, _ = self.preview(robot, 'N04')
            self.assertNotIn(parked, plan['paths'][0])
        self.assertFalse(self.bus.orders)

    def test_each_single_robot_configuration_rejects_the_absent_vehicle(self):
        for robot, absent, goal in ((ONE, TWO, 'N01'), (TWO, ONE, 'N03')):
            with self.subTest(robot=robot):
                self.fleet((robot,))
                rows = {row['robot']: row for row in self.request('state')['fleet']}
                self.assertTrue(rows[robot]['configured'] and rows[robot]['move'])
                self.assertFalse(rows[absent]['configured'] or rows[absent]['move'])
                self.reject(409, 'preview', api.Instruction(robot=absent, command=goal))
                _, body = self.preview(robot, goal)
                self.request('command', body)
                self.assertEqual([r for r, _ in self.bus.orders], [robot])
                self.finish(robot, self.bus.orders[0][1])

    def test_wrong_target_superseded_ticket_and_expiry_despite_fresh_vehicles(self):
        self.fleet()
        _, old = self.preview(ONE, 'N01')
        _, current = self.preview(TWO, 'N03')
        self.reject(409, 'command', old)
        self.reject(409, 'command', current.model_copy(update={'command': '이동 N02'}))
        self.reject(409, 'command', current)
        _, body = self.preview(ONE, 'N01')
        self.reject(409, 'command', body.model_copy(update={'robot': TWO}))
        _, body = self.preview(ONE, 'N01')
        self.now += 60
        self.idle(ONE)
        self.idle(TWO)
        self.reject(409, 'command', body)
        self.assertFalse(self.bus.orders)

    def test_stale_other_vehicle_changed_session_and_transport_reconnection_revoke_preview(self):
        for fault in ('stale', 'session', 'transport', 'heading', 'hold'):
            with self.subTest(fault=fault):
                self.fleet()
                _, body = self.preview(TWO, '이동 N03')
                if fault == 'stale':
                    self.now += 4
                    self.idle(TWO)
                elif fault == 'session':
                    self.report(TWO, robot_session='another-receiver')
                elif fault == 'transport':
                    self.rt.on_disconnect(1)
                    self.bus.generation += 1
                elif fault == 'heading':
                    self.report(ONE, pose=dict(self.rt.states[ONE][2]['pose'], th=0.))
                else:
                    self.report(TWO, hold_ready=False)
                self.reject(409, 'command', body)
                self.assertFalse(self.bus.orders)
                self.assertFalse(self.rt.routes.active())

    def test_unauthorized_or_unconfirmed_requests_and_no_viewer_are_denied(self):
        self.fleet()
        instruction = api.Instruction(robot=ONE, command='N01')
        _, body = self.preview(ONE, 'N01')
        for options in (dict(secret=None), dict(secret='wrong'), dict(origin=None),
                        dict(client='192.0.2.7'), dict(host='localhost:8790'), dict(content='text/plain'),
                        dict(extra=[('x-field-session', WEB)]), dict(extra=[('x-forwarded-host', 'foo')])):
            self.reject(403, 'preview', instruction, **options)
            self.reject(403, 'command', body, **options)
        self.reject(403, 'command', body.model_copy(update=dict(confirmed=False)))
        self.web.twin_peers.clear()
        self.reject(403, 'command', body)
        self.reject(403, 'preview', instruction)
        for data in (dict(robot='physical-3', command='N01'), dict(robot=ONE, command='N01', extra=True)):
            self.assertRaises(ValidationError, api.Instruction, **data)
        self.assertFalse(self.bus.orders)

    def test_duplicate_confirmations_cannot_publish_two_orders(self):
        self.fleet()
        _, body = self.preview(TWO, 'N03')

        def send(_):
            try:
                self.request('command', body)
                return 200
            except HTTPException as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(send, range(2))), [200, 409])
        self.assertEqual(len(self.bus.orders), 1)

    def test_final_enqueue_guard_rechecks_browser_vehicle_and_ticket_without_retrying(self):
        def expire():
            self.now += 60
            self.idle(ONE)
            self.idle(TWO)

        for hazard, revoke in (
                ('viewer', lambda: self.web.twin_peers.clear()),
                ('secret', lambda: setattr(self.web, 'transfer_secret', None)),
                ('hold', lambda: self.report(TWO, hold_ready=False)),
                ('other vehicle', lambda: self.report(ONE, robot_session='replaced')),
                ('heading', lambda: self.report(TWO, pose=dict(self.rt.states[TWO][2]['pose'], th=1.))),
                ('expiry', expire)):
            with self.subTest(hazard=hazard):
                self.fleet()
                _, body = self.preview(TWO, '이동 N03')
                self.bus.before_order = revoke
                self.assertIn('실물 전송 결과 미확인', self.reject(503, 'command', body))
                self.web.transfer_secret = WEB
                self.web.twin_peers.add(1)
                self.assertFalse(self.bus.orders)
                self.assertEqual(self.rt.routes.active()[0]['state'], 'blocked')
                self.assertTrue(self.rt.routes.list_occupancy())
                self.reject(409, 'command', body)
                self.assertFalse(self.bus.orders)

    def test_missing_ack_after_enqueue_never_replays_or_claims_arrival(self):
        self.fleet()
        _, body = self.preview(ONE, '이동 N01')
        self.bus.fail_order = True
        self.assertIn('실물 전송 결과 미확인', self.reject(503, 'command', body))
        self.bus.fail_order = False
        self.rt.tick()
        self.reject(409, 'command', body)
        self.reject(409, 'preview', api.Instruction(robot=TWO, command='N03'))
        self.assertEqual(len(self.bus.orders), 1)
        self.assertEqual(self.rt.routes.active()[0]['state'], 'blocked')
        self.assertTrue(self.rt.routes.list_occupancy())
        self.assertFalse(self.rt.operation_logs.query(event_type='ARRIVAL')['logs'])

    def test_hold_is_bound_to_active_vehicle_and_session_even_without_unreal(self):
        self.fleet()
        _, command = self.preview(ONE, '이동 N01')
        self.request('command', command)
        order = self.bus.orders[0][1]
        stop = api.Hold(robot=ONE, order_id=order['order_id'])
        self.web.twin_peers.clear()
        self.reject(403, 'hold', stop, secret='wrong')
        self.reject(409, 'hold', stop.model_copy(update=dict(robot=TWO)))
        self.reject(409, 'hold', stop.model_copy(update=dict(order_id='other')))
        self.assertFalse(self.bus.holds)
        response = self.request('hold', stop)
        self.assertEqual(self.bus.holds, [(ONE, dict(order_id=order['order_id'], robot_session='fixture-'+ONE,
                                                   map_id=self.rt.map_ref, seq=1))])
        leg = next(r for r in response['fleet'] if r['robot'] == ONE)['active']
        self.assertEqual((leg['state'], leg['can_hold']), ('blocked', False))
        self.reject(409, 'hold', stop)
        self.web.twin_peers.add(1)
        self.reject(409, 'preview', api.Instruction(robot=TWO, command='N03'))
        self.assertTrue(self.rt.routes.list_occupancy())
        self.assertEqual(len(self.bus.holds), 1)
        self.assertFalse(self.rt.operation_logs.query(event_type='ARRIVAL')['logs'])

    def test_hold_failure_is_not_retried_and_never_releases_the_route(self):
        self.fleet()
        _, command = self.preview(TWO, 'N03')
        self.request('command', command)
        stop = api.Hold(robot=TWO, order_id=self.bus.orders[0][1]['order_id'])
        self.bus.fail_hold = True
        self.reject(503, 'hold', stop)
        self.reject(409, 'hold', stop)
        self.assertEqual(len(self.bus.holds), 1)
        self.assertEqual(self.rt.routes.active()[0]['state'], 'blocked')
        self.assertTrue(self.rt.routes.list_occupancy())

    def test_first_vehicle_transfer_needs_grip_permission_at_preview_and_command(self):
        self.fleet()
        self.shelves()
        text = '운반 01 07'
        self.reject(409, 'preview', api.Instruction(robot=ONE, command=text))
        self.idle(ONE, arm=True)
        plan, body = self.preview(ONE, text)
        self.assertEqual([path[-1] for path in plan['paths']], ['D01', 'D02'])
        self.assertEqual(plan['product'], 'milk')
        self.idle(ONE, arm=False)
        self.reject(409, 'command', body)
        self.assertFalse(self.bus.orders)
        self.assertFalse(self.rt.inventory.snapshot()['claims'])
        self.idle(ONE, arm=True)
        _, body = self.preview(ONE, text)
        self.reject(403, 'command', body, secret='wrong')
        snapshot = self.request('command', body)
        (robot, order), = self.bus.orders
        self.assertEqual(robot, ONE)
        self.assertEqual(order['action_at_end'], dict(type='pick', slot_id=1, product_type='milk'))
        self.assertEqual((snapshot['jobs'][0]['robot'], snapshot['jobs'][0]['status']), (ONE, 'picking'))
        self.assertEqual({c['slot_id'] for c in self.rt.inventory.snapshot()['claims']}, {1, 7})
        self.reject(409, 'preview', api.Instruction(robot=TWO, command='N03'))
        for index, (shelf, sid, action, carrying) in enumerate(
                [('N01', 1, 'load', 'milk'), ('N02', 7, 'unload', None)]):
            robot, order = self.bus.orders[index]
            self.assertEqual(robot, ONE)
            self.assertEqual(order['nodes'], plan['paths'][index])
            self.assertEqual(order['action_at_end']['slot_id'], sid)
            path = order['nodes']
            common = dict(order_id=order['order_id'], map_id=self.rt.map_ref, robot_session='fixture-'+ONE)
            event = dict(common, type='rear_clear', event_id=action+'-stop', seq=1, stopped_at=path[-1],
                         cleared_resources=SegmentRules(MAP).cleared(path, 0, len(path)-1))
            self.rt.on_message('event', ONE, event, 1)
            self.now += .02
            rows = [dict(slot_id=k, state='empty', product_type=None, marker_id=None)
                    for k in range(index*4+1, index*4+5)]
            if not carrying:
                rows[2].update(state='occupied', product_type='milk', marker_id=30)
            task = dict(common, type='task_result', event_id=action+'-task', ts=self.now,
                        action=action, shelf=shelf, slot_id=sid, slot=(sid - 1) % 4 + 1,
                        result='done', reason=None, carrying=carrying, item='milk',
                        shelf_state=dict(shelf=shelf, seen=True, wrong_shelf=None, slots=rows))
            self.rt.on_message('task', ONE, task, 1)
            self.idle(ONE, order, arm=True, carrying=carrying)
            self.rt.tick()
        self.assertEqual(len(self.bus.orders), 2)
        self.assertFalse(self.rt.inventory.snapshot()['claims'])
        self.assertEqual(self.request('state')['jobs'][0]['status'], 'completed')
        self.reject(409, 'preview', api.Instruction(robot=ONE, command='이동 N02'))
        after, body = self.preview(ONE, '이동 N07')
        self.assertEqual(after['paths'][0][:2], ['D02', 'N02'])
        self.request('command', body)
        self.finish(ONE, self.bus.orders[-1][1])


if __name__ == '__main__':
    unittest.main()
