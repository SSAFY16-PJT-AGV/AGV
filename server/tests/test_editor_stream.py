"""Display-only contract. No broker, hardware or editor required."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from server.field_twin_mapping import load_field_twin_mapping
from server.twin_websocket import _message

EXAMPLES = Path(__file__).resolve().parents[1] / 'examples'


class EditorStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        projection = json.loads((EXAMPLES / 'mat_ssafy_v3_unreal_sim.json').read_bytes())
        _, cls.mapping = load_field_twin_mapping(EXAMPLES / 'field_unreal_v3.json', projection)

    def setUp(self):
        self.state = dict(map_id=self.mapping.map_ref, last_node='N01', status='MOVING',
                          battery=None, pose={'x': 466, 'y': 148, 'th': 90})
        self.obs = dict(state_received_live=True, state=self.state)
        self.snap = dict(connected=True, ready=True, observation=self.obs, received_at=10., revision=3)

    def test_null_battery_keeps_the_position_in_editor_only(self):
        self.assertIsNone(_message('sim-r1', self.obs, field_mapping=self.mapping))
        row = _message('sim-r1', self.obs, field_mapping=self.mapping, editor=True)['data']
        self.assertIsNone(row['battery'])
        self.assertAlmostEqual(row['x'], .466)
        self.assertAlmostEqual(row['y'], .148)
        self.assertEqual(row['yaw'], 90)

    def test_unmeasured_heading_is_not_zero(self):
        self.state['pose']['th'] = None
        row = _message('sim-r1', self.obs, field_mapping=self.mapping, editor=True)['data']
        self.assertIsNone(row['yaw'])
        self.assertAlmostEqual(row['y'], .148)

    def test_disconnected_retained_wrong_map_and_old_rows_lose_location(self):
        from server.editor_stream import robot_frame
        for bad in (dict(connected=False), dict(ready=False), dict(received_at=8),
                    dict(observation=dict(self.obs, state_received_live=False)),
                    dict(observation=dict(self.obs, connection_report='offline')),
                    dict(observation=dict(self.obs, state=dict(self.state, map_id='wrong')))):
            row = robot_frame('AGV_01', dict(self.snap, **bad), self.mapping, 10)
            self.assertIsNone(row['position'])
            self.assertIsNone(row['risk'])

    def test_risk_requires_coincident_position_and_heading(self):
        from server.editor_stream import robot_frame
        sensor = dict(received_at=10., distance=15)
        def read():
            return robot_frame('AGV_01', self.snap, self.mapping, 10, sensor)
        self.assertEqual(read()['risk']['risk'], 75)
        sensor['received_at'] = 9.3
        self.assertIsNone(read()['risk'])
        sensor['received_at'] = 10
        self.state['pose']['th'] = None
        self.assertIsNone(read()['risk'])
        self.state['pose'] = None
        self.assertIsNone(read()['position'])

    def test_health_report_never_gets_a_fake_pose(self):
        from server.editor_stream import robot_frame
        self.state.update(last_node=None, pose=None, status='OBSERVATION_ONLY')
        row = robot_frame('AGV_01', self.snap, self.mapping, 10)
        self.assertIsNone(row['position'])
        self.assertEqual(row['link'], 'ONLINE')
        self.assertEqual(row['status'], 'OBSERVATION_ONLY')

    def test_recorded_outage_is_local_and_recovery_does_not_move_the_other_robot(self):
        from server.editor_replay import Replay
        replay = Replay()
        for at, expected in ((5, 'ONLINE'), (21, 'OFFLINE'), (26, 'ONLINE')):
            frame = replay.frame(at)
            a, b = frame['robots']
            self.assertEqual(frame['mode'], 'REPLAY')
            self.assertEqual(a['link'], 'ONLINE')
            self.assertEqual(b['link'], expected)
            self.assertIsNotNone(a['position'])
            self.assertEqual(b['position'] is None, expected == 'OFFLINE')
        self.assertEqual(replay.frame(10)['robots'][1]['waiting_for'], 'AGV_01')
        self.assertEqual(replay.frame(21)['robots'][1]['held'], replay.frame(23)['robots'][1]['held'])

    def test_no_shared_claims_during_the_whole_replay(self):
        from server.editor_replay import Replay
        replay = Replay()
        for tick in range(420):
            a, b = replay.frame(tick / 10)['robots']
            self.assertFalse(set(a['held']) & set(b['held']), tick)
            if b['waiting_for']:
                self.assertIn(b['reason'], a['held'])

    def test_waiting_requires_matching_server_ownership(self):
        from server.editor_stream import allocation_view
        runtime = Mock()
        resource = dict(robot_id='sim-r1', kind='node', resource_id='J02')
        world = dict(map_id='mat_ssafy_v3@v0', occupancy=[resource])
        blocker = dict(owner_robot_id='sim-r1', resource=['node', 'J02'])
        runtime.wait_graph.return_value = dict(scope='isolated_simulation', status='observed',
                                               waiting=[dict(robot_id='sim-r2', blockers=[blocker])])
        with patch('server.order_demo_map.read_map', return_value=world):
            held, waiting = allocation_view(runtime)
            self.assertEqual(held['sim-r1'], ['J02'])
            self.assertEqual(waiting, {'sim-r2': ('AGV_01', 'J02')})
            resource['robot_id'] = 'sim-r2'
            self.assertFalse(allocation_view(runtime)[1])
            world['map_id'] = 'wrong'
            self.assertEqual(allocation_view(runtime), ({}, {}))

    def test_replay_does_not_repeat_a_stop_in_its_route(self):
        from server.editor_replay import Replay
        row = Replay().frame(8)['robots'][1]
        self.assertEqual(row['plan'][:3], ['J07', 'J02', 'J03'])

    def test_route_requires_matching_unambiguous_snapshot(self):
        from server.editor_stream import planned_nodes
        item = dict(robot_id='sim-r1', current_node='N01', route=['N07', 'N01', 'J02', 'J03'])
        fleet = dict(robots=[item], stale=False, connected=True)
        self.assertEqual(planned_nodes(fleet, 'sim-r1', 'N01'), ['J02', 'J03'])
        self.assertEqual(planned_nodes(fleet, 'sim-r1', 'N07'), [])
        self.assertEqual(planned_nodes(dict(fleet, stale=True), 'sim-r1', 'N01'), [])
        item['route'].append('N01')
        self.assertEqual(planned_nodes(fleet, 'sim-r1', 'N01'), [])
