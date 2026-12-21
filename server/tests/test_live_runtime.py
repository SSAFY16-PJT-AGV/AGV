import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.live_api import router as live_router
from server.live_runtime import LiveRuntime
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

    def test_arm_missing_means_no_pick_order(self):
        self.feed_initial()
        self.state('N07', capable=False)
        self.runtime.tick()
        self.assertEqual(self.runtime.mqtt.orders, [])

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
