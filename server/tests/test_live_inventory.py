from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from server.live_inventory import LiveInventory, PlanConflict
from server.team_shelf_order_slots import PRODUCT_MARKERS


class LiveInventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='live-inventory-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'inventory.sqlite3'
        self.now = 2000.0
        self.count = 0
        self.allowlist = {'source': 'N01', 'milkcam': 'N02', 'out': 'N06'}
        self.store = self.open()

    def open(self):
        return LiveInventory(self.path, self.allowlist, clock=lambda: self.now)

    def frame(self, shelf, camera, names, *, captured=None):
        self.count += 1
        rows = []
        for index, name in enumerate(names):
            product = name if name in PRODUCT_MARKERS else None
            rows.append({'slot_id': 4 * (int(shelf[1:]) - 1) + index + 1,
                         'state': 'occupied' if product else name,
                         'product_type': product, 'marker_id': PRODUCT_MARKERS.get(product)})
        return {'camera_id': camera, 'capture_id': str(self.count),
                'captured_at': self.now if captured is None else captured, 'shelf_id': shelf, 'slots': rows}

    def observe(self, shelf, camera, names):
        payload = self.frame(shelf, camera, names)
        self.store.ingest('vision/shelf/' + shelf, payload)
        return payload

    def restock_setup(self):
        self.observe('N01', 'source', ['milk', 'milk', 'egg', 'unknown'])
        self.observe('N02', 'milkcam', ['empty', 'empty', 'milk', 'milk'])

    def result(self, job, pick, *, event='action', verified=True, success=True):
        prefix = 'source' if pick else 'destination'
        shelf = job[prefix + '_shelf']
        slot = job[prefix + '_slot_id']
        rows = []
        for i in range(1, 5):
            sid = 4 * (int(shelf[1:]) - 1) + i
            product = job['product_type'] if sid == slot and not pick and verified else None
            state = 'occupied' if product else ('empty' if sid == slot and verified else 'unknown')
            row = {'slot': i, 'slot_id': sid, 'state': state, 'product_type': product,
                   'item': product or state}
            if product:
                row['marker_id'] = PRODUCT_MARKERS[product]
            rows.append(row)
        return {'type': 'task_result', 'event_id': event, 'robot_session': job['robot_session'],
                'ts': self.now, 'map_id': 'mat_ssafy_v3@v0',
                'order_id': job['pickup_order_id' if pick else 'delivery_order_id'],
                'action': 'load' if pick else 'unload', 'shelf': shelf,
                'slot': (slot - 1) % 4 + 1, 'slot_id': slot, 'item': job['product_type'],
                'result': 'done' if success else 'failed', 'reason': None if success else 'arm_failed',
                'carrying': job['product_type'] if pick else None,
                'shelf_state': {'shelf': shelf, 'seen': True, 'wrong_shelf': None, 'slots': rows}}

    def register(self, milk, *, revision=0, target=0, customer=True):
        return self.store.configure_plan(
            revision=revision, initial={p: milk if p == 'milk' else [0]*4 for p in PRODUCT_MARKERS},
            targets={p: target if p == 'milk' else 0 for p in PRODUCT_MARKERS},
            customer={p: customer and p == 'milk' for p in PRODUCT_MARKERS})

    def test_fifo_only_verified_pick_debits_once_and_next_front_needs_observation(self):
        self.register([5, 0, 0, 0])
        self.observe('N06', 'out', ['empty']*4)
        self.assertIsNone(self.store.plan_shipment('milk'))
        self.observe('N02', 'milkcam', ['milk', 'empty', 'empty', 'empty'])
        job = self.store.plan_shipment('milk')
        self.assertEqual((job['source_slot_id'], job['destination_slot_id']), (5, 21))
        with self.assertRaises(PlanConflict):
            self.register([8, 0, 0, 0], revision=1)
        job = self.store.claim_job(job['job_id'], 'bot', 'session', 'pick', 'place')
        self.now += 1
        result = self.result(job, True)
        for _ in range(2):
            self.assertEqual(self.store.record_task_result('bot', result)['state'], 'carried')
        plan = self.store.snapshot()['plan']
        self.assertEqual(plan['initial']['milk'], [5, 0, 0, 0])
        self.assertEqual(plan['on_hand']['milk'], [4, 0, 0, 0])
        self.assertEqual(plan['revision'], 2)
        self.store.mark_delivery_dispatched(job['job_id'])
        self.now += 1
        self.store.record_task_result('bot', self.result(job, False, event='placed'))
        plan = self.register([4, 0, 0, 0], revision=2, target=1)
        self.assertEqual(plan['initial']['milk'][0], 5)
        self.assertEqual(plan['on_hand']['milk'][0], 4)
        self.now += 1
        self.observe('N06', 'out', ['empty']*4)
        self.assertIsNone(self.store.plan_shipment('milk'))
        self.observe('N02', 'milkcam', ['milk', 'empty', 'empty', 'empty'])
        self.assertEqual(self.store.plan_shipment('milk')['source_slot_id'], 5)
        reopened = self.open().snapshot()
        self.assertEqual(reopened['plan'], plan)
        self.assertFalse(reopened['slots'][4]['fresh'])

    def test_fifo_following_item_before_grab_verification_is_not_proof(self):
        self.register([5, 0, 0, 0])
        self.observe('N02', 'milkcam', ['milk', 'empty', 'empty', 'empty'])
        self.observe('N06', 'out', ['empty']*4)
        job = self.store.plan_shipment('milk')
        job = self.store.claim_job(job['job_id'], 'bot', 'session', 'pick', 'place')
        self.now += 1
        result = self.result(job, True)
        result['shelf_state']['slots'][0].update(state='occupied', product_type='milk', marker_id=30, item='milk')
        self.assertEqual(self.store.record_task_result('bot', result)['state'], 'unknown')
        self.assertEqual(self.store.snapshot()['plan']['on_hand']['milk'][0], 5)
        self.assertEqual(len(self.store.snapshot()['claims']), 2)

    def test_fifo_blocks_disabled_missing_and_conflicting_lanes(self):
        self.register([0, 0, 0, 0], target=0)
        self.observe('N01', 'source', ['milk']*4)
        self.observe('N06', 'out', ['empty']*4)
        self.observe('N02', 'milkcam', ['milk', 'empty', 'empty', 'empty'])
        self.assertIsNone(self.store.plan_shipment('milk'))
        self.register([1, 0, 0, 0], revision=1, customer=False)
        self.assertIsNone(self.store.plan_shipment('milk'))
        self.assertIsNone(self.store.plan_replenishment())
        self.register([1, 0, 0, 0], revision=2, target=2)
        self.now += 1
        self.observe('N02', 'milkcam', ['empty']*4)
        self.assertIsNone(self.store.plan_replenishment())
        self.now += 1
        self.observe('N02', 'milkcam', ['milk', 'empty', 'empty', 'empty'])
        job = self.store.plan_replenishment()
        self.assertEqual(job['destination_slot_id'], 6)
        self.assertIsNone(self.store.plan_shipment('milk'))
        job = self.store.claim_job(job['job_id'], 'bot', 'session', 'pick', 'place')
        self.now += 1
        self.store.record_task_result('bot', self.result(job, True))
        self.assertEqual(self.store.snapshot()['plan']['on_hand']['milk'], [1, 0, 0, 0])
        self.store.mark_delivery_dispatched(job['job_id'])
        self.now += 1
        self.store.record_task_result('bot', self.result(job, False, event='placed'))
        self.assertEqual(self.store.snapshot()['plan']['on_hand']['milk'], [1, 1, 0, 0])
        self.assertIsNone(self.store.plan_replenishment())

    def test_claimed_slot_pairs_are_unique_across_concurrent_planners(self):
        self.restock_setup()
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [job for job in pool.map(lambda _: self.store.plan_replenishment(), range(3)) if job]
        self.assertEqual(len(jobs), 2)
        self.assertEqual({j['source_slot_id'] for j in jobs}, {1, 2})
        self.assertEqual({j['destination_slot_id'] for j in jobs}, {5, 6})
        self.assertEqual({j['source_node'] for j in jobs}, {'D01'})
        self.assertEqual({j['destination_node'] for j in jobs}, {'D02'})
        self.assertEqual(len(self.store.snapshot()['claims']), 4)
        self.assertIsNone(self.store.plan_replenishment())

    def test_exact_frame_replay_is_idempotent_and_conflicting_replay_is_rejected(self):
        old = self.observe('N01', 'source', ['milk', 'empty', 'empty', 'unknown'])
        self.now += 1
        newer = self.observe('N01', 'source', ['empty', 'empty', 'empty', 'unknown'])
        for frame in (old, newer):
            self.assertEqual(self.store.ingest('vision/shelf/N01', frame)['status'], 'duplicate')
        changed = deepcopy(old)
        changed['slots'][0]['state'] = 'empty'
        changed['slots'][0]['product_type'] = changed['slots'][0]['marker_id'] = None
        with self.assertRaisesRegex(ValueError, 'different content'):
            self.store.ingest('vision/shelf/N01', changed)
        late = self.frame('N01', 'source', ['milk'] * 4, captured=self.now - 0.5)
        with self.assertRaisesRegex(ValueError, 'not newer'):
            self.store.ingest('vision/shelf/N01', late)
        self.assertEqual(self.store.snapshot()['slots'][0]['state'], 'empty')

    def test_invalid_stale_unknown_and_wrong_product_do_not_replenish(self):
        self.observe('N01', 'source', ['milk'] * 4)
        self.observe('N02', 'milkcam', ['milk', 'milk', 'empty', 'unknown'])
        self.assertIsNone(self.store.plan_replenishment())
        self.now += 1
        self.observe('N02', 'milkcam', ['milk', 'milk', 'empty', 'tissue'])
        self.assertIsNone(self.store.plan_replenishment())
        self.now += 6
        self.observe('N02', 'milkcam', ['empty'] * 4)
        self.assertIsNone(self.store.plan_replenishment())
        self.assertEqual(self.store.snapshot()['slots'][0]['state'], 'unknown')
        stale = self.frame('N01', 'source', ['milk'] * 4, captured=self.now - 10)
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.store.ingest('vision/shelf/N01', stale)
        unauthorized = self.frame('N02', 'source', ['empty'] * 4)
        with self.assertRaisesRegex(ValueError, 'not allowed'):
            self.store.ingest('vision/shelf/N02', unauthorized)
        invalid = self.frame('N02', 'milkcam', ['empty'] * 4)
        invalid['slots'][1]['slot_id'] = 5
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            self.store.ingest('vision/shelf/N02', invalid)

    def test_robot_observations_fill_shelves_without_fixed_camera(self):
        base = {'type': 'shelf_state', 'event_id': 'a1', 'robot_session': 'session', 'ts': self.now,
                'map_id': 'mat_ssafy_v3@v0', 'order_id': 'observe1', 'phase': 'before',
                'shelf': 'N01', 'seen': True, 'wrong_shelf': None,
                'slots': self.frame('N01', 'source', ['milk', 'empty', 'unknown', 'unknown'])['slots']}
        with self.assertRaisesRegex(ValueError, 'envelope'):
            self.store.record_shelf_observation('physical-1', base, robot_session='other', map_id='mat_ssafy_v3@v0')
        self.store.record_shelf_observation('physical-1', base, robot_session='session', map_id='mat_ssafy_v3@v0')
        self.observe('N02', 'milkcam', ['empty'] * 4)
        self.assertEqual(self.store.plan_replenishment()['source_slot_id'], 1)

    def test_task_results_must_correlate_and_verify_shelf_before_committing(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        job = self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')
        self.now += 1
        picked = self.result(job, True, event='pick')
        with self.assertRaisesRegex(ValueError, 'bound robot'):
            self.store.record_task_result('physical-2', picked)
        self.assertEqual(self.store.record_task_result('physical-1', picked)['state'], 'carried')
        self.assertEqual(self.store.snapshot()['slots'][0]['state'], 'empty')
        self.assertEqual(self.store.record_task_result('physical-1', picked)['state'], 'carried')
        # The original empty destination is still exclusively held. It is
        # checked on arrival even after the fixed-camera freshness deadline.
        self.now += 20
        self.store.mark_delivery_dispatched(job['job_id'])
        self.now += 1
        placed = self.result(job, False, event='place')
        self.assertEqual(self.store.record_task_result('physical-1', placed)['state'], 'completed')
        self.assertEqual(self.store.record_task_result('physical-1', placed)['state'], 'completed')
        self.assertEqual(self.store.snapshot()['slots'][4]['product_type'], 'milk')
        self.assertEqual(self.store.snapshot()['claims'], [])
        conflict = dict(placed, carrying='milk')
        with self.assertRaisesRegex(ValueError, 'different content'):
            self.store.record_task_result('physical-1', conflict)

    def test_servo_only_done_remains_unknown_without_shelf_observation(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        job = self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')
        self.now += 1
        result = self.result(job, True, event='servo-only')
        result['shelf_state'] = None
        result['verification'] = {'method': 'servo_feedback', 'payload_confirmed': False}
        recorded = self.store.record_task_result('physical-1', result)
        self.assertEqual('unknown', recorded['state'])
        self.assertEqual('physical action result lacks matching shelf verification', recorded['reason'])
        self.assertEqual(2, len(self.store.snapshot()['claims']))

    def test_verified_actions_finish_despite_later_camera_occlusion(self):
        self.observe('N01', 'source', ['milk', 'empty', 'empty', 'empty'])
        self.observe('N02', 'milkcam', ['empty'] * 4)
        self.observe('N06', 'out', ['empty'] * 4)
        job = self.store.plan_replenishment()
        job = self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')

        self.now += 1
        picked = self.result(job, True, event='pick')
        self.now += .1
        self.observe('N01', 'source', ['empty'] * 4)
        self.now += .1
        self.observe('N01', 'source', ['unknown', 'empty', 'empty', 'empty'])
        self.assertEqual(self.store.record_task_result('physical-1', picked)['state'], 'carried')
        source = self.store.snapshot()['slots'][0]
        self.assertEqual((source['state'], source['observer'], source['observed_at']),
                         ('unknown', 'camera:source', self.now))
        self.assertEqual(len(self.store.snapshot()['claims']), 2)

        self.store.mark_delivery_dispatched(job['job_id'])
        self.now += 1
        placed = self.result(job, False, event='place')
        # An equal timestamp unknown also cannot invent a known camera view.
        self.observe('N02', 'milkcam', ['unknown', 'empty', 'empty', 'empty'])
        self.assertEqual(self.store.record_task_result('physical-1', placed)['state'], 'completed')
        destination = self.store.snapshot()['slots'][4]
        self.assertEqual((destination['state'], destination['observer'], destination['observed_at']),
                         ('unknown', 'camera:milkcam', self.now))
        self.assertFalse(self.store.snapshot()['claims'])
        self.assertIsNone(self.store.plan_shipment('milk'))

        self.now += .1
        self.observe('N02', 'milkcam', ['milk', 'empty', 'empty', 'empty'])
        shipment = self.store.plan_shipment('milk')
        self.assertEqual((shipment['source_slot_id'], shipment['destination_slot_id']), (5, 21))

    def test_newer_known_contradiction_still_blocks_verified_task(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        job = self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')
        self.now += 1
        picked = self.result(job, True, event='pick')
        self.now += .1
        self.observe('N01', 'source', ['milk', 'milk', 'egg', 'unknown'])
        outcome = self.store.record_task_result('physical-1', picked)
        self.assertEqual(outcome['state'], 'unknown')
        self.assertIn('contradicts', outcome['reason'])
        self.assertEqual(self.store.snapshot()['slots'][0]['state'], 'occupied')
        self.assertEqual(len(self.store.snapshot()['claims']), 2)

    def test_later_occlusion_cannot_hide_a_newer_known_contradiction(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        job = self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')
        self.now += 1
        picked = self.result(job, True, event='pick')
        self.now += .1
        self.observe('N01', 'source', ['milk', 'milk', 'egg', 'unknown'])
        self.now += .1
        self.observe('N01', 'source', ['unknown', 'milk', 'egg', 'unknown'])
        outcome = self.store.record_task_result('physical-1', picked)
        self.assertEqual(outcome['state'], 'unknown')
        self.assertIn('contradicts', outcome['reason'])
        self.assertEqual(self.store.snapshot()['slots'][0]['state'], 'unknown')
        self.assertEqual(len(self.store.snapshot()['claims']), 2)

    def test_failed_or_unverified_task_stays_unknown_and_retains_both_claims(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        job = self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')
        self.now += 1
        invalid = self.result(job, True, verified=False)
        self.now += .1
        self.observe('N01', 'source', ['unknown', 'milk', 'egg', 'unknown'])
        with self.assertRaisesRegex(ValueError, 'bound robot'):
            self.store.record_task_result('physical-2', invalid)
        self.assertEqual(self.store.record_task_result('physical-1', invalid)['state'], 'unknown')
        self.assertEqual(len(self.store.snapshot()['claims']), 2)
        with self.assertRaisesRegex(ValueError, 'never-assigned'):
            self.store.cancel_reserved(job['job_id'])

    def test_restart_preserves_claims_but_requires_new_observations(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        self.store.claim_job(job['job_id'], 'physical-1', 'session-1', 'pickup-1', 'deliver-1')
        restarted = self.open()
        self.assertEqual(restarted.get_job(job['job_id'])['state'], 'unknown')
        self.assertEqual(len(restarted.snapshot()['claims']), 2)
        self.assertTrue(all(row['state'] == 'unknown' for row in restarted.snapshot()['slots']))
        self.assertIsNone(restarted.plan_replenishment())
        self.now += 1
        for shelf, camera, names in (('N01', 'source', ['milk', 'milk', 'egg', 'unknown']),
                                     ('N02', 'milkcam', ['empty', 'empty', 'milk', 'milk'])):
            restarted.ingest('vision/shelf/' + shelf, self.frame(shelf, camera, names))
        another = restarted.plan_replenishment()
        self.assertEqual((another['source_slot_id'], another['destination_slot_id']), (2, 6))

    def test_disconnect_invalidation_keeps_claims_and_requires_new_captures(self):
        source = self.observe('N01', 'source', ['milk', 'milk', 'empty', 'empty'])
        destination = self.observe('N02', 'milkcam', ['empty'] * 4)
        job = self.store.plan_replenishment()
        self.store.invalidate_observations()
        self.assertEqual({row['slot_id'] for row in self.store.snapshot()['claims']}, {1, 5})
        self.assertEqual(self.store.snapshot()['slots'][0]['state'], 'unknown')
        self.assertEqual(self.store.snapshot()['slots'][0]['observed_state'], 'occupied')
        self.assertIsNone(self.store.plan_replenishment())
        self.store.ingest('vision/shelf/N01', source)
        self.store.ingest('vision/shelf/N02', destination)
        self.assertIsNone(self.store.plan_replenishment())
        with self.assertRaisesRegex(ValueError, 'fresh observation'):
            self.store.claim_job(job['job_id'], 'physical-1', 'session', 'pickup', 'delivery')
        self.now += 1
        self.observe('N01', 'source', ['milk', 'milk', 'empty', 'empty'])
        self.observe('N02', 'milkcam', ['empty'] * 4)
        self.assertEqual(self.store.claim_job(job['job_id'], 'physical-1', 'session',
                                              'pickup', 'delivery')['state'], 'picking')

    def test_reposition_allows_bounded_held_observation_only_when_explicit(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        self.now += 20
        with self.assertRaisesRegex(ValueError, 'fresh observation'):
            self.store.claim_job(job['job_id'], 'physical-1', 'session', 'pickup', 'delivery')
        self.assertEqual(self.store.claim_job(job['job_id'], 'physical-1', 'session', 'pickup', 'delivery',
                                              allow_held_observation=True)['state'], 'picking')

    def test_held_observation_never_bypasses_contradiction_disconnect_or_expiration(self):
        self.restock_setup()
        job = self.store.plan_replenishment()
        self.now += 1
        self.observe('N02', 'milkcam', ['unknown', 'empty', 'milk', 'milk'])
        with self.assertRaisesRegex(ValueError, 'fresh observation'):
            self.store.claim_job(job['job_id'], 'physical-1', 'session', 'pickup', 'delivery',
                                 allow_held_observation=True)
        self.now += 1
        self.observe('N02', 'milkcam', ['empty', 'empty', 'milk', 'milk'])
        self.store.invalidate_observations()
        with self.assertRaisesRegex(ValueError, 'fresh observation'):
            self.store.claim_job(job['job_id'], 'physical-1', 'session', 'pickup', 'delivery',
                                 allow_held_observation=True)
        self.now += 121
        self.observe('N01', 'source', ['milk', 'milk', 'egg', 'unknown'])
        self.observe('N02', 'milkcam', ['empty', 'empty', 'milk', 'milk'])
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.store.claim_job(job['job_id'], 'physical-1', 'session', 'pickup', 'delivery',
                                 allow_held_observation=True)

    def test_n06_uses_dedicated_product_slot_and_keeps_duplicate_shipments_out(self):
        self.observe('N02', 'milkcam', ['milk', 'milk', 'empty', 'empty'])
        self.observe('N06', 'out', ['empty', 'empty', 'empty', 'empty'])
        job = self.store.plan_shipment('milk')
        self.assertEqual((job['source_slot_id'], job['destination_slot_id']), (5, 21))
        self.assertEqual(job['kind'], 'shipment')
        self.assertIsNone(self.store.plan_shipment('milk'))
        self.store.cancel_reserved(job['job_id'])
        self.assertEqual(len(self.store.snapshot()['claims']), 0)
        self.assertIsNotNone(self.store.plan_shipment('milk'))


if __name__ == '__main__':
    unittest.main()
