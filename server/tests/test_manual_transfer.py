"""Exact physical slot reservations with temporary databases and a fake transport."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server.live_inventory import LiveInventory, PlanConflict, PRODUCT_SHELVES
from server.live_runtime import LiveRuntime
from server.manual_transfer import submit
from server.route_occurrence import occurrence_clearance
from server.tests.test_live_runtime import Clock, MAP, Transport, slot


ROBOT = 'physical-2'


class ManualTransferTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'subprocess.Popen'):
            self.enterContext(patch(target, side_effect=AssertionError('offline only')))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        self.cameras = {f'N0{i}': f'camera{i}' for i in range(1, 7)}
        self.allow = {camera: shelf for shelf, camera in self.cameras.items()}
        self.path = self.root / 'inventory.sqlite'
        self.store = LiveInventory(self.path, self.allow, clock=self.clock)

    def observe(self, shelf, *items):
        self.clock.advance()
        start = 4 * (int(shelf[1:]) - 1) + 1
        rows = [slot(start + i, item) for i, item in enumerate(items or [None] * 4)]
        self.store.ingest('vision/shelf/' + shelf,
                          dict(camera_id=self.cameras[shelf], capture_id=str(self.clock()),
                               shelf_id=shelf, captured_at=self.clock(), slots=rows))

    def test_exact_source_including_nonfirst_lane_for_each_sorted_shipment(self):
        self.observe('N06')
        for i, (product, shelf) in enumerate(PRODUCT_SHELVES.items()):
            self.observe(shelf, *([product] * 4))
            source, target = 8 + i*4, 21 + i
            job = self.store.reserve_transfer(source, target)
            self.assertEqual((job['kind'], job['state'], job['product_type']),
                             ('shipment', 'reserved', product))
            self.assertEqual((job['source_slot_id'], job['destination_slot_id']), (source, target))
            self.assertEqual(self.store.pending_jobs(), [job])
            self.store.verify_pickup_claim(job['job_id'])
            self.store.cancel_reserved(job['job_id'])
        self.assertEqual(self.store.snapshot()['claims'], [])

    def test_invalid_or_misassigned_slots_never_fall_back_to_other_stock(self):
        self.observe('N02', 'milk', 'milk', 'egg', None)
        self.observe('N06')
        for pair in ((True, 21), ('5', 21), (5, 21.), (0, 21), (5, 25), (5, 5),
                     (5, 8), (6, 22), (7, 23)):
            with self.subTest(pair=pair), self.assertRaises(ValueError):
                self.store.reserve_transfer(*pair)
        with self.assertRaises(PlanConflict):
            self.store.reserve_transfer(8, 21)
        self.observe('N06', 'juice', None, None, None)
        self.assertRaises(PlanConflict, self.store.reserve_transfer, 5, 21)
        self.assertFalse(self.store.snapshot()['jobs'])

    def test_both_observations_must_be_current_and_rechecked_after_claim(self):
        self.observe('N02', 'milk', None, None, None)
        self.assertRaises(PlanConflict, self.store.reserve_transfer, 5, 21)
        self.clock.now += 6
        self.observe('N06')
        self.assertRaises(PlanConflict, self.store.reserve_transfer, 5, 21)
        self.clock.now += 6
        self.observe('N02', 'milk', None, None, None)
        self.assertRaises(PlanConflict, self.store.reserve_transfer, 5, 21)
        self.observe('N06')
        job = self.store.reserve_transfer(5, 21)
        self.store.invalidate_observations('N06')
        self.assertRaises(ValueError, self.store.verify_pickup_claim, job['job_id'])
        reopened = LiveInventory(self.path, self.allow, clock=self.clock)
        self.assertEqual(reopened.pending_jobs(), [job])
        self.assertRaises(ValueError, reopened.verify_pickup_claim, job['job_id'])
        self.assertEqual(len(reopened.snapshot()['claims']), 2)

    def test_no_simultaneous_disjoint_or_duplicate_jobs_even_after_uncertain_result(self):
        self.observe('N02', 'milk', None, None, None)
        self.observe('N03', 'tissue', None, None, None)
        self.observe('N06')

        def reserve(pair):
            try:
                return self.store.reserve_transfer(*pair)
            except PlanConflict:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(reserve, [(5, 21), (9, 22)] * 2))
        job, = [item for item in results if item]
        self.store.mark_unknown(job['job_id'], 'outcome unknown')
        self.assertIsNone(reserve((5, 21)))
        self.assertIsNone(reserve((9, 22)))
        self.assertEqual(len(self.store.snapshot()['claims']), 2)

    def test_storage_balance_sales_authorization_and_exact_replenishment(self):
        self.observe('N01', 'milk', 'milk', None, None)
        self.observe('N02', 'milk', None, None, None)
        self.observe('N06')
        for rev, (qty, enabled) in enumerate(((0, True), (1, False))):
            self.store.configure_plan(revision=rev,
                initial={p: [qty, 0, 0, 0] for p in PRODUCT_SHELVES},
                targets={p: 2 for p in PRODUCT_SHELVES},
                customer={p: enabled for p in PRODUCT_SHELVES})
            self.assertRaises(PlanConflict, self.store.reserve_transfer, 5, 21)
            if not qty:
                self.assertRaises(PlanConflict, self.store.reserve_transfer, 2, 8)
        job = self.store.reserve_transfer(2, 8)
        self.assertEqual((job['source_slot_id'], job['destination_slot_id'], job['kind']),
                         (2, 8, 'replenishment'))
        self.store.verify_pickup_claim(job['job_id'])

    def test_verified_pick_still_requires_a_current_claimed_vacancy_before_placement(self):
        self.observe('N02', 'milk', None, None, None)
        self.observe('N06')
        job_id = self.store.reserve_transfer(5, 21)['job_id']
        verify = self.store.verify_fresh_destination
        self.assertRaises(ValueError, verify, job_id)
        self.store.claim_job(job_id, ROBOT, 'trial', 'grab', 'put')
        self.assertRaises(ValueError, verify, job_id)
        self.clock.advance()
        result = dict(type='task_result', event_id='loaded', robot_session='trial',
                      ts=self.clock(), map_id=self.store.map_id, order_id='grab', action='load',
                      shelf='N02', slot=1, slot_id=5, item='milk', result='done', reason=None,
                      carrying='milk', shelf_state=dict(shelf='N02', seen=True, wrong_shelf=None,
                                                      slots=[slot(i) for i in range(5, 9)]))
        self.assertEqual(self.store.record_task_result(ROBOT, result)['state'], 'carried')
        verify(job_id)
        self.clock.now += 6
        self.assertRaises(ValueError, verify, job_id)
        self.observe('N06')
        self.store.mark_delivery_dispatched(job_id)
        verify(job_id)
        self.observe('N06', 'egg', None, None, None)
        self.assertRaises(ValueError, verify, job_id)
        self.observe('N06')
        self.store.mark_unknown(job_id, 'lost robot')
        self.assertRaises(ValueError, verify, job_id)
        self.assertEqual(len(self.store.snapshot()['claims']), 2)

    def test_runtime_consumes_exact_pair_and_requires_verified_pick_then_place(self):
        rt = LiveRuntime(self.root / 'routes.sqlite', self.path, MAP,
                         {ROBOT: dict(start_node='N07', incoming_edge='E11', twin_id='AGV_02')},
                         self.cameras, dispatch_enabled=True, auto_observe=False, manual_transfer=True,
                         clock=self.clock, monotonic=self.clock, transport_factory=Transport)
        self.addCleanup(rt.stop)
        self.store = rt.inventory
        self.observe('N02', 'milk', None, None, 'milk')
        self.observe('N06')
        rt.on_message('conn', ROBOT, 'online', 1)

        def idle(node, order=None, carrying=None):
            self.clock.advance()
            x, y = rt.geometry.nodes[node]
            pose = dict(x=x, y=y, th=None, src='node')
            if order is None:
                pose.update(th=round(rt.geometry.heading_at_end('E11'), 1), src='start')
            rt.on_message('state', ROBOT, dict(ts=self.clock(), map_id=rt.map_ref,
                robot_session='test-02', status='IDLE', last_node=node, edge=None, next_node=None,
                progress=None, pose=pose, hold_ready=True, battery=None, error=None, rejected=None, task=None,
                carrying=carrying, order_id=order and order['order_id'], seq=1 if order else None,
                released_until=node if order else None, task_capabilities=dict(observe=True, pick_place=True)), 1)

        idle('N07')
        rt.tick()
        self.assertFalse(rt.mqtt.orders)
        job = submit(rt, 8, 21)
        self.assertRaises(PlanConflict, submit, rt, 5, 21)
        for index, (action, shelf, sid, carrying) in enumerate(
                [('pick', 'N02', 8, 'milk'), ('place', 'N06', 21, None)]):
            self.assertEqual(len(rt.mqtt.orders), index + 1)
            robot, order = rt.mqtt.orders[index]
            self.assertEqual(robot, ROBOT)
            self.assertEqual(order['action_at_end'], dict(type=action, slot_id=sid, product_type='milk'))
            goal = order['released_until']
            self.assertEqual(goal, 'D' + shelf[1:])
            common = dict(robot_session='test-02', map_id=rt.map_ref, order_id=order['order_id'])
            cleared = occurrence_clearance(MAP, order['nodes'], 0)
            rt.on_message('event', ROBOT, dict(common, type='rear_clear', event_id=action+'-rear',
                seq=1, stopped_at=goal, cleared_resources=[list(x) for x in cleared]), 1)
            self.clock.advance()
            first = 5 if index == 0 else 21
            rows = [slot(first, 'milk')] + [slot(first+i) for i in range(1, 4)]
            result = dict(common, type='task_result', event_id=action+'-done', ts=self.clock(),
                          action='load' if index == 0 else 'unload', shelf=shelf, slot_id=sid,
                          slot=(sid-1)%4+1, item='milk', result='done', reason=None, carrying=carrying,
                          shelf_state=dict(shelf=shelf, seen=True, wrong_shelf=None, slots=rows))
            rt.on_message('task', ROBOT, result, 1)
            idle(goal, order, carrying)
            rt.tick()
        self.assertEqual(len(rt.mqtt.orders), 2)
        self.assertEqual(self.store.get_job(job['job_id'])['state'], 'completed')
        self.assertFalse(self.store.snapshot()['claims'])
        self.assertEqual(self.store.record_task_result(ROBOT, result)['state'], 'completed')


if __name__ == '__main__':
    unittest.main()
