"""Physical distance projection without sockets, devices, or dispatch."""
import os
import time
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.live_api import router
from server.live_risk import LiveRisk
from server.live_twin import LiveTwin, TrackingProjection


class LiveRiskTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'AGV_RISK_PHYSICAL': '1'}, clear=True))
        self.clock = self.enterContext(patch('time.monotonic', return_value=10.))
        self.enterContext(patch('time.time', return_value=100.))
        self.runtime = SimpleNamespace(operation_logs=SimpleNamespace(source='live'),
                                       robots={}, twin=LiveTwin({}))
        self.service = MagicMock()
        self.tracking = TrackingProjection()
        self.sample(1)
        self.risk = LiveRisk(self.runtime, self.service, self.tracking)
        self.snapshot = dict(state='live', map_id='warehouse_01', robots=[dict(
            robot_id='physical-1', agv_id='AGV_01', source='patch', x=1.493, y=.868,
            current_node='N06', yaw=None, captured_at=100.)])
        self.tracking.update(self.snapshot, 100.)

    def sample(self, revision, distance=15., stamp=10.):
        self.service.risk_observation.return_value = dict(revision=revision, distance=distance, received_at=stamp)

    def test_no_preconnection_replay_and_at_most_one_new_sample_per_interval(self):
        self.assertIsNone(self.risk.update(self.snapshot))
        self.sample(2)
        self.assertEqual(self.risk.update(self.snapshot), dict(type='robot.risk', schema_version='1.0',
            data=dict(agv_id='AGV_01', x=1.493, y=.868, yaw=None, source='ultrasonic',
                      distance_cm=15., risk=75, status='HIGH')))
        self.service.risk_observation.assert_called_with('physical-1')
        self.sample(3, 8.)
        self.clock.return_value = 10.29
        self.assertIsNone(self.risk.update(self.snapshot))
        self.clock.return_value = 10.3
        self.assertEqual(self.risk.update(self.snapshot)['data']['risk'], 100)
        self.clock.return_value = 10.7
        self.assertIsNone(self.risk.update(self.snapshot))

    def test_unknown_invalid_expired_or_mismatched_observations(self):
        for rev, (distance, stamp) in enumerate([(None, 10), (15, 9), (15, 11), (199, 10),
                                                (True, 10), (float('nan'), 10)], 2):
            self.sample(rev, distance, stamp)
            self.assertIsNone(self.risk.update(self.snapshot))
        for rev, changes in enumerate([dict(captured_at=99.), dict(robot_id='physical-2'),
                                       dict(source='photo'), dict(agv_id='AGV_02')], 10):
            self.sample(rev)
            snap = dict(self.snapshot, robots=[dict(self.snapshot['robots'][0], **changes)])
            self.tracking.update(snap, 100.)
            self.assertIsNone(self.risk.update(snap))
        self.tracking.update(self.snapshot, 100.)
        self.assertIsNone(self.risk.update(self.snapshot))

    def test_registered_robot_uses_only_official_current_state(self):
        runtime = self.runtime
        runtime.robots = {'physical-1': {}}
        runtime.twin = LiveTwin({'physical-1': 'AGV_01'})
        runtime.mqtt = SimpleNamespace(ready=True)
        runtime.lock = RLock()
        runtime._current = MagicMock(return_value=None)
        risk = LiveRisk(runtime, self.service, None)
        self.sample(2)
        self.assertIsNone(risk.update(self.snapshot))
        state = dict(ts=99., status='IDLE', last_node='N01', map_id='mat_ssafy_v3@v0')
        runtime._current.return_value = state
        self.sample(3)
        self.assertIsNone(risk.update(self.snapshot))
        state['ts'] = 100.
        runtime.twin.robot_state('physical-1', state)
        self.sample(4)
        self.assertEqual(risk.update(self.snapshot)['data']['x'], .466)

    def test_opt_in_and_live_only(self):
        for env in ({'AGV_RISK_PHYSICAL': '0'}, {'AGV_SIM_CONFIG': 'sim'}, {'AGV_LIVE_DEMO': '1'}):
            with patch.dict(os.environ, env):
                self.assertIsNone(LiveRisk(self.runtime, self.service, self.tracking).read)
        self.runtime.operation_logs.source = 'simulation'
        self.assertIsNone(LiveRisk(self.runtime, self.service, self.tracking).read)


class LiveRiskSocketTests(unittest.TestCase):
    def test_authenticated_camera_stream_uses_post_connect_distance_only(self):
        token = 'T' * 32
        self.enterContext(patch.dict(os.environ, dict(AGV_RISK_PHYSICAL='1', AGV_PASSIVE_PATCH='1',
                                                     AGV_OBSERVATION_API_TOKEN=token), clear=True))
        app = FastAPI()
        app.include_router(router)
        sample = dict(revision=1, received_at=time.monotonic(), distance=5.)
        service = app.state.mqtt_service = MagicMock()
        service.risk_observation.return_value = sample

        def camera():
            if sample['revision'] == 2:
                return {}
            sample.update(revision=2, received_at=time.monotonic(), distance=35.)
            pose = dict(robot_id='physical-1', agv_id='AGV_01', source='patch', current_node='N06',
                        x=1.493, y=.868, yaw=None, captured_at=time.time())
            return dict(tracking=dict(state='live', map_id='warehouse_01', robots=[pose]))

        app.state.live_runtime = SimpleNamespace(twin=LiveTwin({}), robots={}, dispatch_enabled=False,
            practice_camera=camera, operation_logs=SimpleNamespace(source='live'))
        client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 31042))
        with client.websocket_connect('ws://127.0.0.1/ws/live-digital-twin',
                                      headers={'Authorization': 'Bearer ' + token}) as socket:
            self.assertEqual(socket.receive_json()['type'], 'robot.state')
            msg = socket.receive_json()
            self.assertEqual((msg['type'], msg['data']['distance_cm']), ('robot.risk', 35.))
            self.assertFalse(socket.receive_json()['data']['position_valid'])
