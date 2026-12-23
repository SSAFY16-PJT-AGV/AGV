"""Whole-leg empty releases. All state and clearance reports are synthetic."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agv.link.segments import SegmentRules
from agv.nav import NavMap
from server.allocation_store import AllocationConflict
from server.field_map_planner import plan_field_route
from server.live_route_store import LiveRouteStore
from server.operation_log_store import OperationLogStore
from server.route_occurrence import occurrence_clearance, plan_occurrence_segment, plan_patch_segment


MAP = json.loads((Path(__file__).resolve().parents[2] / 'maps/mat_ssafy_v3.json').read_bytes())
ROBOT, SESSION = 'physical-2', 'receiver-test'


class LivePatchMoveTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'subprocess.Popen'):
            self.enterContext(patch(target, side_effect=AssertionError('offline only')))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = folder / 'routes.sqlite3'
        self.logs = OperationLogStore(self.db, {ROBOT: 'AGV_02'}, source='simulation')
        self.store = LiveRouteStore(self.db, MAP, operation_logs=self.logs)
        self.rules = SegmentRules(MAP)

    def path(self, entry, target):
        return plan_field_route(MAP, map_ref=self.store.map_ref, incoming_edge=entry, goal=target)

    def prepare(self, entry='E6', target='N03', order_id='move-1'):
        path = self.path(entry, target)
        if not self.store.idle():
            self.assertTrue(self.store.park(ROBOT, SESSION, path.nodes[0], entry))
        order = self.store.prepare(order_id, 'move', ROBOT, SESSION, 1, path,
                                   {'type': 'none'}, order_id, 100.)
        self.assertEqual(order['nodes'], list(path.nodes))
        self.assertEqual(set(self.store.list_occupancy()), self.rules.resources(path.nodes))
        self.store.attempt(order_id)
        self.store.acknowledged(order_id)
        common = dict(order_id=order_id, seq=1, map_id=self.store.map_ref, robot_session=SESSION)
        self.event = dict(common, event_id=order_id+'-stop', type='rear_clear', stopped_at=target,
                          cleared_resources=self.rules.cleared(path.nodes, 0, len(path.nodes)-1))
        xy = next(row['pos'] for row in MAP['nodes'] if row['id'] == target)
        self.state = dict(common, status='IDLE', last_node=target, released_until=target,
                          carrying=None, task=None, edge=None, next_node=None, rejected=None,
                          error=None, progress=None, pose=dict(x=xy[0], y=xy[1], src='node'))
        self.moving = dict(self.state, status='MOVING', last_node=path.nodes[0], pose=None,
                           next_node=path.nodes[1], edge=list(path.nodes[:2]), progress=.3)
        self.leg = self.store.leg(order_id)
        return path

    def events(self):
        return [row['event_type'] for row in self.logs.query()['logs']]

    def test_resource_contract_for_both_patch_headings_and_parked_spurs(self):
        graph = NavMap(MAP)
        count = 0
        for index in range(1, 9):
            parent = f'N{index:02d}'
            entries = list(graph.edges_into(parent)) + [f'E_D{index:02d}']
            for entry in entries:
                for destination in range(1, 9):
                    if destination == index:
                        continue
                    target = f'N{destination:02d}'
                    with self.subTest(entry=entry, target=target):
                        path = self.path(entry, target)
                        segment = plan_patch_segment(MAP, path.nodes)
                        self.assertEqual(segment.nodes, path.nodes)
                        self.assertEqual(set(segment.resources), self.rules.resources(path.nodes))
                        cleared = self.rules.cleared(path.nodes, 0, len(path.nodes)-1)
                        self.assertEqual(set(segment.resources) - {('node', target)}, set(map(tuple, cleared)))
                        count += 1
        self.assertEqual(count, 168)

    def test_verified_patch_handoff_and_next_order_without_a_shelf_action(self):
        route = self.prepare('E_D06', 'N03')
        self.assertFalse(self.events())
        self.store.finish('move-1', self.event, self.state, None)
        self.assertFalse(self.store.list_occupancy())
        self.assertEqual(self.store.idle()[ROBOT], dict(session=SESSION, node='N03',
                                                       incoming=route.edge_ids[-1], last_order='move-1'))
        self.assertEqual(self.events(), ['DEPARTURE', 'ARRIVAL'])
        self.prepare(route.edge_ids[-1], 'N02', 'move-2')
        self.store.note_movement(self.leg, self.moving)
        self.store.note_movement(self.leg, self.moving)
        self.store.finish('move-2', self.event, self.state, None)
        self.assertEqual(self.events(), ['DEPARTURE', 'ARRIVAL', 'MOVE', 'DEPARTURE', 'ARRIVAL'])
        self.assertEqual(self.store.idle()[ROBOT]['node'], 'N02')
        self.assertEqual(self.store.blocked_resources('other'), {('node', 'N02')})
        self.assertFalse(self.store.active())

    def test_empty_patch_release_exclusive_and_never_changes_shelf_waiting_rules(self):
        path = self.path('E6', 'N03')
        self.assertRaises(ValueError, plan_occurrence_segment, MAP, path.nodes, 0)
        self.assertRaises(ValueError, occurrence_clearance, MAP, path.nodes, 0)
        self.assertRaises(ValueError, plan_patch_segment, MAP, ['D06', 'N06'])
        self.assertRaises(ValueError, plan_patch_segment, MAP, ['J07', 'N03'])
        self.assertRaises(ValueError, plan_patch_segment, MAP, ['N03', 'D03', 'N03'])
        self.store.park(ROBOT, SESSION, 'N06', 'E6')
        for phase, action, route in (
                ('pick', {'type': 'pick', 'slot_id': 9, 'product_type': 'tissue'}, path),
                ('move', {'type': 'pick', 'slot_id': 9, 'product_type': 'tissue'}, path),
                ('move', {'type': 'none'}, self.path('E6', 'D03'))):
            with self.subTest(phase=phase, route=route.nodes), self.assertRaises((AllocationConflict, ValueError)):
                self.store.prepare('job', phase, ROBOT, SESSION, 1, route, action, 'order', 100.)
        self.assertFalse(self.store.list_occupancy())
        self.assertFalse(self.store.active())

    def test_stale_mismatched_or_duplicate_evidence_cannot_release_occupancy(self):
        self.prepare()
        cleared = self.event['cleared_resources']
        for change in (dict(seq=True), dict(order_id='other'), dict(robot_session='previous'),
                       dict(stopped_at='N02'), dict(cleared_resources=cleared[:-1]),
                       dict(cleared_resources=cleared + [cleared[0]]),
                       dict(cleared_resources=cleared + [['node', 'N03']])):
            self.assertRaises(AllocationConflict, self.store.finish, 'move-1',
                              dict(self.event, **change), self.state, None)
        for change in (dict(status='MOVING'), dict(rejected={}), dict(carrying='milk'),
                       dict(pose=dict(src='interp', x=693, y=868)), dict(progress=0),
                       dict(pose=dict(src='node', x=1, y=1)), dict(seq=2)):
            self.assertRaises(AllocationConflict, self.store.finish, 'move-1',
                              self.event, dict(self.state, **change), None)
        self.assertRaises(AllocationConflict, self.store.finish, 'move-1', self.event, self.state, {})
        self.assertTrue(self.store.list_occupancy())
        self.assertFalse(self.events())
        self.assertEqual(self.store.idle()[ROBOT]['node'], 'N06')

    def test_blocked_move_logs_progress_once_without_arrival_and_retains_road(self):
        self.prepare()
        for change in (dict(progress=0.), dict(progress=True), dict(seq=True), dict(order_id='other'),
                       dict(robot_session='different'), dict(edge=None), dict(status='IDLE'),
                       dict(edge=['N06', 'D06'], next_node='D06'), dict(carrying='tissue')):
            self.store.note_movement(self.leg, dict(self.moving, **change))
        self.assertFalse(self.events())
        self.store.note_movement(self.leg, self.moving)
        self.store.note_movement(self.leg, self.moving)
        self.store.block('move-1')
        self.store.block('move-1')
        self.assertEqual(self.events(), ['MOVE', 'MOVE_UNCONFIRMED'])
        for row in self.logs.query()['logs']:
            self.assertEqual((row['current_node'], row['target_node']), (None, 'N03'))
        self.assertRaises(AllocationConflict, self.store.finish, 'move-1', self.event, self.state, None)
        self.assertTrue(self.store.list_occupancy())

    def test_broker_ack_and_process_restart_alone_never_report_movement(self):
        self.prepare()
        restarted = LiveRouteStore(self.db, MAP, operation_logs=self.logs)
        self.assertEqual(restarted.leg('move-1')['state'], 'blocked')
        restarted.note_movement(self.leg, self.moving)
        self.assertFalse(self.events())
        self.assertTrue(restarted.list_occupancy())

    def test_lost_origin_ownership_does_not_commit_a_new_idle_location(self):
        self.prepare()
        with self.store._write() as db:
            db.execute('UPDATE live_idle SET node=? WHERE robot=?', ('N01', ROBOT))
        self.assertRaises(AllocationConflict, self.store.finish, 'move-1', self.event, self.state, None)
        self.assertTrue(self.store.list_occupancy())
        self.assertEqual(self.store.leg('move-1')['state'], 'published')
        self.assertFalse(self.events())


if __name__ == '__main__':
    unittest.main()
