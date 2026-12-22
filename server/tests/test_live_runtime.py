import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.live_api import router as live_router
from server.live_runtime import LiveRuntime
from server.live_route_store import LiveRouteStore
from server.allocation_store import AllocationConflict
from server.field_map_planner import plan_field_route
from server.route_occurrence import occurrence_clearance
from server.team_shelf_order_slots import PRODUCT_MARKERS


MAP = json.loads((Path(__file__).resolve().parents[2] / 'maps/mat_ssafy_v3.json').read_text(encoding='utf-8'))
ROBOT = 'physical-1'


class Clock:
    now = 1797872400.0

    def __call__(self):
        return self.now

    def advance(self):
        self.now += 0.2


class Transport:
    ready = True
    generation = 1

    def __init__(self, robots, cameras, **kwargs):
        self.orders = []

    def publish_order(self, robot, order, *, expected_generation, can_publish, publish_guard):
        with publish_guard():
            if not can_publish() or expected_generation != self.generation:
                raise RuntimeError('stale fake transport')
            self.orders.append((robot, order))
        return dict(broker_acked=True, generation=self.generation)

    def snapshot(self):
        return dict(ready=self.ready, generation=self.generation)

    def stop(self):
        pass


def slot(slot_id, item=None):
    return dict(slot_id=slot_id, state='occupied' if item else 'empty', product_type=item,
                marker_id=PRODUCT_MARKERS[item] if item else None)


class LiveRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        root = Path(self.tmp.name)
        self.runtime = LiveRuntime(root / 'routes.sqlite', root / 'inventory.sqlite', MAP,
                                   {ROBOT: dict(start_node='N07', incoming_edge='E11', twin_id='AGV_01')},
                                   {'N01': 'source', 'N02': 'milk-shelf', 'N06': 'customer'},
                                   dispatch_enabled=True, transport_factory=Transport,
                                   clock=self.clock, monotonic=self.clock)
        self.addCleanup(self.runtime.stop)
        self.runtime.on_message('conn', ROBOT, 'online', 1)
        self.state('N07')

    def camera(self, shelf, camera_id, rows, capture='1'):
        self.clock.advance()
        self.runtime.on_message('vision', shelf, dict(camera_id=camera_id, capture_id=capture,
                                                        captured_at=self.clock(), shelf_id=shelf, slots=rows), 1)

    def state(self, node, order=None, carrying=None, capable=True):
        self.clock.advance()
        self.runtime.on_message('state', ROBOT, dict(ts=self.clock(), map_id='mat_ssafy_v3@v0',
            robot_session='session-1', status='IDLE', last_node=node, edge=None, next_node=None,
            progress=None, pose=None, battery=None, error=None, rejected=None, task=None, carrying=carrying,
            order_id=order['order_id'] if order else None, seq=1 if order else None,
            released_until=node if order else None,
            task_capabilities=dict(observe=True, pick_place=capable)), 1)

    def feed_initial(self):
        self.camera('N01', 'source', [slot(1, 'milk'), slot(2), slot(3), slot(4)])
        self.camera('N02', 'milk-shelf', [slot(n) for n in range(5, 9)])
        self.camera('N06', 'customer', [slot(21, 'milk'), slot(22, 'tissue'), slot(23, 'egg'), slot(24, 'juice')])

    def finish_leg(self, order, rows, carrying, *, before_result=None):
        cleared = occurrence_clearance(MAP, order['nodes'], 0)
        self.runtime.on_message('event', ROBOT, dict(type='rear_clear', event_id=order['order_id'] + '-rear',
            robot_session='session-1', map_id=order['map_id'], seq=1, order_id=order['order_id'],
            stopped_at=order['released_until'], cleared_resources=[list(x) for x in cleared]), 1)
        action = order['action_at_end']
        slot_id = action['slot_id']
        self.clock.advance()
        shelf = 'N%02d' % ((slot_id - 1) // 4 + 1)
        result = dict(type='task_result', event_id=order['order_id'] + '-result', robot_session='session-1',
                      ts=self.clock(), map_id=order['map_id'], order_id=order['order_id'],
                      action='load' if action['type'] == 'pick' else 'unload', shelf=shelf,
                      slot=(slot_id - 1) % 4 + 1, slot_id=slot_id, item=action['product_type'],
                      result='done', reason=None, carrying=carrying,
                      shelf_state=dict(shelf=shelf, seen=True, wrong_shelf=None, slots=rows))
        if before_result:
            before_result()
        self.runtime.on_message('task', ROBOT, result, 1)
        self.state(order['released_until'], order=order, carrying=carrying)
        self.runtime.tick()

    def test_inventory_to_pick_place_and_ordered_twin(self):
        self.feed_initial()
        self.runtime.tick()
        [(_, pickup)] = self.runtime.mqtt.orders
        self.assertEqual(pickup['action_at_end'], dict(type='pick', slot_id=1, product_type='milk'))
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'published')
        revision, _ = self.runtime.twin.events_since()

        # A camera seeing the product removed ahead of the arm result cannot
        # empty the Unreal source slot before its verified grab animation.
        def camera_before_result():
            self.camera('N01', 'source', [slot(n) for n in range(1, 5)], capture='2')
            _, messages = self.runtime.twin.events_since(revision)
            self.assertFalse(any(m['type'] == 'shelf.inventory' and m['data']['shelf_id'] == 'SHELF_INPUT'
                                 and m['data']['slot_index'] == 0 for m in messages))

        self.finish_leg(pickup, [slot(n) for n in range(1, 5)], 'milk', before_result=camera_before_result)
        pickup_messages = self.runtime.twin.events_since(revision)[1]
        types = [m['type'] for m in pickup_messages]
        self.assertIn('robot.action', types)
        self.assertEqual(len(self.runtime.mqtt.orders), 2)
        _, delivery = self.runtime.mqtt.orders[-1]
        self.assertEqual(delivery['action_at_end'], dict(type='place', slot_id=5, product_type='milk'))
        self.assertEqual(delivery['nodes'][0], pickup['released_until'])
        self.finish_leg(delivery, [slot(5, 'milk'), slot(6), slot(7), slot(8)], None)
        snapshot = self.runtime.inventory.snapshot()
        self.assertEqual(snapshot['jobs'][0]['state'], 'completed')
        self.assertEqual(snapshot['slots'][4]['product_type'], 'milk')
        self.assertFalse(snapshot['claims'])
        self.assertFalse(self.runtime.routes.active())
        self.assertEqual(self.runtime.routes.idle()[ROBOT]['node'], 'D02')
        self.assertEqual(len(self.runtime.mqtt.orders), 2)
        self.assertEqual([m['data']['action'] for m in self.runtime.twin.events_since(revision)[1]
                          if m['type'] == 'robot.action'], ['grab', 'place'])

    def test_camera_occlusion_commits_verified_action_without_inventing_stock_projection(self):
        self.feed_initial()
        self.runtime.tick()
        _, pickup = self.runtime.mqtt.orders[0]
        revision, _ = self.runtime.twin.events_since()

        def hide_source():
            unknown = dict(slot_id=1, state='unknown', product_type=None, marker_id=None)
            self.camera('N01', 'source', [unknown, slot(2), slot(3), slot(4)], capture='hidden-source')

        self.finish_leg(pickup, [slot(n) for n in range(1, 5)], 'milk', before_result=hide_source)
        _, delivery = self.runtime.mqtt.orders[-1]

        def hide_destination():
            unknown = dict(slot_id=5, state='unknown', product_type=None, marker_id=None)
            self.camera('N02', 'milk-shelf', [unknown, slot(6), slot(7), slot(8)], capture='hidden-destination')

        self.finish_leg(delivery, [slot(5, 'milk'), slot(6), slot(7), slot(8)], None, before_result=hide_destination)
        snapshot = self.runtime.inventory.snapshot()
        self.assertEqual(snapshot['jobs'][0]['state'], 'completed')
        self.assertEqual((snapshot['slots'][0]['state'], snapshot['slots'][4]['state']), ('unknown', 'unknown'))
        self.assertFalse(snapshot['claims'])
        self.assertFalse(self.runtime.routes.active())

        def changes():
            messages = self.runtime.twin.events_since(revision)[1]
            return [message['data']['action'] if message['type'] == 'robot.action'
                    else ('stock', message['data']['shelf_id'], message['data']['occupied'])
                    for message in messages if message['type'] == 'robot.action'
                    or message['type'] == 'shelf.inventory'
                    and message['data']['slot_index'] == 0
                    and message['data']['shelf_id'] in ('SHELF_INPUT', 'SHELF_MILK')]

        self.assertEqual(changes(), ['grab', 'place'])
        self.camera('N01', 'source', [slot(n) for n in range(1, 5)], capture='visible-source')
        self.camera('N02', 'milk-shelf', [slot(5, 'milk'), slot(6), slot(7), slot(8)], capture='visible-destination')
        self.assertEqual(changes(), ['grab', 'place', ('stock', 'SHELF_INPUT', False),
                                     ('stock', 'SHELF_MILK', True)])

    def test_disconnect_preserves_route_and_slot_claims(self):
        self.feed_initial()
        self.runtime.tick()
        self.runtime.on_disconnect(2)
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'blocked')
        self.assertTrue(self.runtime.routes.list_occupancy())
        self.assertEqual(self.runtime.inventory.snapshot()['jobs'][0]['state'], 'unknown')
        self.assertEqual(len(self.runtime.inventory.snapshot()['claims']), 2)
        self.runtime.tick()
        self.assertEqual(len(self.runtime.mqtt.orders), 1)
        self.runtime.on_disconnect(3)
        [log] = self.runtime.operation_logs.query()['logs']
        self.assertEqual((log['event_type'], log['current_node']), ('PICK_UNCONFIRMED', None))

    def test_live_logs_require_local_authenticated_live_server(self):
        app = FastAPI()
        app.include_router(live_router)
        with patch.dict(os.environ, AGV_OBSERVATION_API_TOKEN='Z' * 32), \
                TestClient(app, client=('127.0.0.1', 50000), base_url='http://127.0.0.1') as client:
            self.assertEqual(client.get('/logs').status_code, 401)
            client.headers['Authorization'] = 'Bearer ' + 'Z' * 32
            self.assertEqual(client.get('/logs').status_code, 503)
            app.state.live_runtime = self.runtime
            self.assertEqual(client.get('/logs', headers={'Origin': 'http://localhost'}).status_code, 403)
            for query in ('after_id=-1', 'limit=0', 'limit=1001'):
                self.assertEqual(client.get('/logs?' + query).status_code, 422)
            self.assertEqual(client.get('/logs?after_id=9').json(),
                             {'logs': [], 'has_more': False, 'next_after_id': 9})

    def test_failed_task_result_keeps_claims_and_never_logs_success_or_arrival(self):
        self.feed_initial()
        self.runtime.tick()
        _, pickup = self.runtime.mqtt.orders[0]
        self.assertFalse(self.runtime.operation_logs.query()['logs'])
        result = dict(type='task_result', event_id='failed', robot_session='session-1', ts=self.clock(),
                      map_id=pickup['map_id'], order_id=pickup['order_id'], action='load', shelf='N01',
                      slot=1, slot_id=1, item='milk', result='failed', reason='verify_failed', carrying=None)
        self.runtime.on_message('task', ROBOT, result, 1)
        self.state(pickup['released_until'], order=pickup)
        self.runtime.tick()
        self.assertEqual(len(self.runtime.inventory.snapshot()['claims']), 2)
        [log] = self.runtime.operation_logs.query()['logs']
        self.assertEqual((log['event_type'], log['shelf_id']), ('PICK_FAILED', 'SHELF_INPUT'))

    def test_log_projection_failure_isolated_from_verified_route(self):
        self.feed_initial()
        self.runtime.tick()
        _, pickup = self.runtime.mqtt.orders[0]
        store = self.runtime.operation_logs
        original = store.record

        def interrupted(*args, **kwargs):
            original(*args, **kwargs)
            raise ValueError('simulated projection failure')

        with patch.object(store, 'record', interrupted), self.assertLogs('server.live_route_store', 'ERROR'):
            self.finish_leg(pickup, [slot(n) for n in range(1, 5)], 'milk')
        self.assertFalse(store.query()['logs'])
        self.assertEqual(self.runtime.routes.leg(pickup['order_id'])['state'], 'finished')
        self.assertEqual(self.runtime.mqtt.orders[-1][1]['action_at_end']['type'], 'place')

    def test_arm_missing_means_no_pick_order(self):
        self.feed_initial()
        self.state('N07', capable=False)
        self.runtime.tick()
        self.assertEqual(self.runtime.mqtt.orders, [])

    def test_invalid_live_camera_and_old_generation_cannot_authorize_dispatch(self):
        self.feed_initial()
        self.runtime.on_invalid('vision', 'N02', 1)
        self.assertEqual(self.runtime.inventory.snapshot()['slots'][4]['state'], 'unknown')
        self.assertEqual(self.runtime.inventory.snapshot()['slots'][0]['state'], 'occupied')
        self.clock.advance()
        self.runtime.on_message('vision', 'N02', dict(camera_id='milk-shelf', capture_id='old-generation',
            captured_at=self.clock(), shelf_id='N02', slots=[slot(n) for n in range(5, 9)]), 0)
        self.assertEqual(self.runtime.inventory.snapshot()['slots'][4]['state'], 'unknown')
        self.runtime.tick()
        self.assertFalse(self.runtime.mqtt.orders)
        self.camera('N02', 'milk-shelf', [slot(n) for n in range(5, 9)], capture='fresh')
        self.runtime.tick()
        self.assertEqual(len(self.runtime.mqtt.orders), 1)

    def test_reordered_state_does_not_erase_newer_evidence_and_malformed_revokes_it(self):
        current = self.runtime._current(ROBOT)
        self.assertIsNotNone(current)
        self.runtime.on_message('state', ROBOT, dict(current, ts=self.clock() - 20), 1)
        self.assertEqual(self.runtime._current(ROBOT), current)
        self.runtime.on_invalid('state', ROBOT, 0)
        self.assertEqual(self.runtime._current(ROBOT), current)
        self.runtime.on_invalid('state', ROBOT, 1)
        self.assertIsNone(self.runtime._current(ROBOT))
        self.feed_initial()
        self.runtime.tick()
        self.assertFalse(self.runtime.mqtt.orders)
        self.state('N07')
        self.runtime.tick()
        self.assertEqual(len(self.runtime.mqtt.orders), 1)

    def test_offline_state_does_not_project_until_online_and_then_ages_out(self):
        self.runtime.on_message('conn', ROBOT, 'offline', 1)
        self.state('N07')
        self.assertIsNone(self.runtime._current(ROBOT))
        data = self.runtime.twin.events_since()[1][0]['data']
        self.assertEqual(data['status'], 'offline')
        self.assertFalse(data['position_valid'])

        self.runtime.on_message('conn', ROBOT, 'online', 1)
        self.assertIsNotNone(self.runtime._current(ROBOT))
        data = self.runtime.twin.events_since()[1][0]['data']
        self.assertEqual(data['status'], 'idle')
        self.assertTrue(data['position_valid'])

        self.clock.now += self.runtime.state_max_age + 0.1
        self.runtime.tick()
        self.assertNotIn(ROBOT, self.runtime.states)
        data = self.runtime.twin.events_since()[1][0]['data']
        self.assertEqual(data['status'], 'stale')
        self.assertFalse(data['position_valid'])

    def test_active_leg_ignores_previous_parked_state_but_blocks_wrong_release(self):
        self.feed_initial()
        self.runtime.tick()
        _, order = self.runtime.mqtt.orders[0]
        self.state('N07')
        self.runtime.tick()
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'published')

        self.clock.advance()
        state = dict(self.runtime._current(ROBOT), ts=self.clock(), status='MOVING',
                     order_id=order['order_id'], seq=2, released_until=order['released_until'])
        self.runtime.on_message('state', ROBOT, state, 1)
        self.runtime.tick()
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'blocked')
        self.assertTrue(self.runtime.routes.list_occupancy())
        self.assertEqual(self.runtime.inventory.snapshot()['jobs'][0]['state'], 'unknown')

    def test_active_leg_blocks_robot_moving_under_different_order(self):
        self.feed_initial()
        self.runtime.tick()
        self.clock.advance()
        self.runtime.on_message('state', ROBOT, dict(self.runtime._current(ROBOT),
            ts=self.clock(), status='MOVING', order_id='unrelated', seq=1, released_until='D07'), 1)
        self.runtime.tick()
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'blocked')
        self.assertTrue(self.runtime.routes.list_occupancy())
        self.assertEqual(self.runtime.inventory.snapshot()['jobs'][0]['state'], 'unknown')

    def test_newer_source_contradiction_before_mqtt_enqueue_blocks_pickup(self):
        self.feed_initial()
        original = self.runtime.mqtt.publish_order

        def publish(*args, **kwargs):
            self.camera('N01', 'source', [slot(n) for n in range(1, 5)], capture='source-removed')
            return original(*args, **kwargs)

        self.runtime.mqtt.publish_order = publish
        self.runtime.tick()
        self.assertFalse(self.runtime.mqtt.orders)
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'blocked')
        snapshot = self.runtime.inventory.snapshot()
        self.assertEqual(snapshot['jobs'][0]['state'], 'unknown')
        self.assertEqual({row['slot_id'] for row in snapshot['claims']}, {1, 5})

    def test_newer_destination_contradiction_before_mqtt_enqueue_blocks_delivery(self):
        self.feed_initial()
        self.runtime.tick()
        _, pickup = self.runtime.mqtt.orders[0]
        original = self.runtime.mqtt.publish_order

        def publish(robot, order, **kwargs):
            if order['action_at_end']['type'] == 'place':
                self.camera('N02', 'milk-shelf', [slot(5, 'tissue'), slot(6), slot(7), slot(8)],
                            capture='destination-occupied')
            return original(robot, order, **kwargs)

        self.runtime.mqtt.publish_order = publish
        self.finish_leg(pickup, [slot(n) for n in range(1, 5)], 'milk')
        self.assertEqual(len(self.runtime.mqtt.orders), 1)
        self.assertEqual(self.runtime.routes.active()[0]['state'], 'blocked')
        snapshot = self.runtime.inventory.snapshot()
        self.assertEqual(snapshot['jobs'][0]['state'], 'unknown')
        self.assertEqual({row['slot_id'] for row in snapshot['claims']}, {1, 5})

    def test_unattempted_stale_claim_is_cancelled_instead_of_permanent_pending(self):
        self.feed_initial()
        self.state('N07', capable=False)
        self.runtime.tick()
        self.assertEqual(len(self.runtime.inventory.pending_jobs()), 1)
        self.clock.now += 6
        self.state('N07', capable=False)
        self.runtime.tick()
        self.assertFalse(self.runtime.inventory.pending_jobs())
        snapshot = self.runtime.inventory.snapshot()
        self.assertEqual(snapshot['jobs'][0]['state'], 'cancelled')
        self.assertFalse(snapshot['claims'])

    def test_route_witness_edges_must_match_the_reserved_map(self):
        routes = self.runtime.routes
        self.assertTrue(routes.park(ROBOT, 'session-1', 'N07', 'E11'))
        route = plan_field_route(MAP, map_ref='mat_ssafy_v3@v0', incoming_edge='E11', goal='D01')
        wrong = route._replace(edge_ids=route.edge_ids[:-1] + ('E11',))
        with self.assertRaisesRegex(AllocationConflict, 'direction evidence'):
            routes.prepare('job-test', 'pick', ROBOT, 'session-1', 1, wrong,
                           {'type': 'pick', 'slot_id': 1, 'product_type': 'milk'}, 'wrong', self.clock())
        self.assertFalse(routes.active())
        self.assertFalse(routes.list_occupancy())

    def test_route_block_between_verification_and_finish_keeps_occupancy(self):
        routes = self.runtime.routes
        self.assertTrue(routes.park(ROBOT, 'session-1', 'N07', 'E11'))
        route = plan_field_route(MAP, map_ref='mat_ssafy_v3@v0', incoming_edge='E11', goal='D01')
        order = routes.prepare('job-test', 'reposition', ROBOT, 'session-1', 1, route,
                               {'type': 'none'}, 'reposition', self.clock())
        routes.attempt(order['order_id'])
        routes.acknowledged(order['order_id'])
        event = dict(type='rear_clear', event_id='done', robot_session='session-1',
                     order_id=order['order_id'], seq=1, map_id=order['map_id'], stopped_at='D01',
                     cleared_resources=[list(x) for x in occurrence_clearance(MAP, order['nodes'], 0)])
        state = dict(robot_session='session-1', map_id=order['map_id'], order_id=order['order_id'],
                     last_node='D01', released_until='D01', seq=1, status='IDLE', error=None,
                     edge=None, next_node=None, task=None, carrying=None)
        original = routes.verify_completion

        def verify_then_block(*args, **kwargs):
            leg = original(*args, **kwargs)
            routes.block(order['order_id'])
            return leg

        routes.verify_completion = verify_then_block
        before = routes.list_occupancy()
        with self.assertRaises(AllocationConflict):
            routes.finish(order['order_id'], event, state, None)
        self.assertEqual(routes.list_occupancy(), before)
        self.assertEqual(routes.idle()[ROBOT]['node'], 'N07')
        self.assertEqual(routes.active()[0]['state'], 'blocked')
        altered = dict(MAP, revision='unrecognized')
        with self.assertRaisesRegex(AllocationConflict, 'map identity differs'):
            LiveRouteStore(routes.path, altered)

    def test_second_parked_robot_is_reserved_in_existing_allocation_journal(self):
        routes = self.runtime.routes
        self.assertTrue(routes.park(ROBOT, 'session-1', 'N07', 'E11'))
        self.assertTrue(routes.park('physical-2', 'session-2', 'N01', 'E12'))
        overlapping = plan_field_route(MAP, map_ref='mat_ssafy_v3@v0', incoming_edge='E11', goal='D01')
        self.assertIn('N01', overlapping.nodes)
        with self.assertRaises(AllocationConflict):
            routes.prepare('job-test', 'pick', ROBOT, 'session-1', 1, overlapping,
                           {'type': 'pick', 'slot_id': 1, 'product_type': 'milk'}, 'blocked-pick', self.clock())
        self.assertFalse(routes.active())
        self.assertFalse(routes.list_occupancy())
        self.assertEqual(routes.idle()['physical-2']['node'], 'N01')

    def test_local_plan_save_validation_conflicts_and_dispatch(self):
        app = FastAPI()
        app.state.live_runtime = self.runtime
        app.include_router(live_router)
        body = dict(revision=0, initial={p: [0]*4 for p in PRODUCT_MARKERS},
                    targets={p: 0 for p in PRODUCT_MARKERS}, customer={p: False for p in PRODUCT_MARKERS})
        origin = 'http://127.0.0.1'
        with TestClient(app, client=('127.0.0.1', 50000), base_url=origin) as client:
            self.assertEqual(client.put('/live/plan', json=body).status_code, 403)
            client.headers['Origin'] = 'http://localhost'
            self.assertEqual(client.put('/live/plan', json=body).status_code, 403)
            client.headers['Origin'] = origin
            for bad in ([True, 1, 2, 3], [-1, 0, 0, 0], [100, 0, 0, 0], [1], ['5', 0, 0, 0]):
                invalid = dict(body, initial=dict(body['initial'], milk=bad))
                self.assertEqual(client.put('/live/plan', json=invalid).status_code, 422)
            self.assertEqual(client.put('/live/plan', json=dict(body, dispatch_enabled=True)).status_code, 422)
            saved = client.put('/live/plan', json=body)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(client.get('/live/status').json()['inventory']['plan'], saved.json())
            self.assertEqual(client.put('/live/plan', json=body).status_code, 409)
            self.feed_initial()
            self.runtime.tick()
            self.assertFalse(self.runtime.mqtt.orders)
            body['targets']['milk'] = 1
            body['revision'] = 1
            self.assertEqual(client.put('/live/plan', json=body).status_code, 200)
            self.runtime.tick()
            self.assertEqual(self.runtime.mqtt.orders[0][1]['action_at_end']['type'], 'pick')
            body['revision'] = 2
            self.assertEqual(client.put('/live/plan', json=body).status_code, 409)

    def test_existing_twin_endpoint_and_status(self):
        from server.twin_websocket import router as twin_router
        self.feed_initial()
        app = FastAPI()
        app.state.live_runtime = self.runtime
        app.include_router(twin_router)
        app.include_router(live_router)
        with TestClient(app, client=('127.0.0.1', 50000), base_url='http://127.0.0.1') as client:
            status = client.get('/live/status')
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()['inventory']['slots'][0]['product_type'], 'milk')
            with client.websocket_connect('ws://127.0.0.1/ws/digital-twin') as ws:
                self.assertEqual(ws.receive_json()['type'], 'shelf.inventory')

    def test_observe_source_and_reposition_for_existing_moving_order_contract(self):
        root = Path(self.tmp.name)
        rt = LiveRuntime(root / 'routes-observe.sqlite', root / 'inventory-observe.sqlite', MAP,
                         {ROBOT: dict(start_node='N07', incoming_edge='E11', twin_id='AGV_01')},
                         {'N02': 'milk-shelf'}, dispatch_enabled=True, transport_factory=Transport,
                         clock=self.clock, monotonic=self.clock)
        self.addCleanup(rt.stop)
        self.runtime = rt
        rt.on_message('conn', ROBOT, 'online', 1)
        self.state('N07')
        self.camera('N02', 'milk-shelf', [slot(n) for n in range(5, 9)])
        rt.tick()
        (_, observe) = rt.mqtt.orders[-1]
        self.assertEqual(observe['action_at_end'], {'type': 'observe', 'shelf': 'N01'})

        def rear(order):
            rt.on_message('event', ROBOT, dict(type='rear_clear', event_id=order['order_id'] + '-rear',
                robot_session='session-1', map_id=order['map_id'], seq=1, order_id=order['order_id'],
                stopped_at=order['released_until'], cleared_resources=[list(x) for x in
                    occurrence_clearance(MAP, order['nodes'], 0)]), 1)

        rear(observe)
        self.clock.advance()
        rt.on_message('task', ROBOT, dict(type='task_result', event_id='observe-result',
            robot_session='session-1', ts=self.clock(), map_id=observe['map_id'], order_id=observe['order_id'],
            action='observe', shelf='N01', slot=None, slot_id=None, item=None, result='done', reason=None,
            carrying=None, shelf_state=dict(shelf='N01', seen=True, wrong_shelf=None,
                                           slots=[slot(1, 'milk'), slot(2), slot(3), slot(4)])), 1)
        self.state('D01', order=observe)
        rt.tick()
        (_, move_away) = rt.mqtt.orders[-1]
        self.assertEqual(move_away['action_at_end'], {'type': 'none'})
        self.assertEqual(move_away['released_until'], 'D07')
        self.clock.now += 20  # shelf observation is older than the automatic-claim TTL
        self.state('D07', order=move_away)
        rear(move_away)
        rt.tick()
        (_, pickup) = rt.mqtt.orders[-1]
        self.assertEqual(pickup['action_at_end'], {'type': 'pick', 'slot_id': 1, 'product_type': 'milk'})
        self.assertEqual(len(rt.mqtt.orders), 3)


if __name__ == '__main__':
    unittest.main()
