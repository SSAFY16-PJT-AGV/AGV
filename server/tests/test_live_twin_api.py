"""Native live WebSocket authentication and unavailable-state projection."""
import os
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient

from server.live_api import router as live_router
from server.live_twin import LiveTwin, TrackingProjection
from server.map_tracking import JetsonTracking, TTL
from server.twin_websocket import router as native_router


class LiveTwinApiTest(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(live_router)
        self.app.include_router(native_router)
        self.twin = LiveTwin({'physical-1': 'AGV_01'})
        self.twin.invalidate_robot('physical-1', status='offline')
        self.app.state.live_runtime = SimpleNamespace(twin=self.twin)
        self.http = TestClient(self.app, base_url='http://127.0.0.1:8000', client=('127.0.0.1', 31042))
        self.url = 'ws://127.0.0.1:8000/ws/digital-twin'
        self.native_token = 'A' * 32
        self.observation_token = 'B' * 32
        self.env = {'AGV_TWIN_UNREAL_TOKEN': self.native_token, 'AGV_OBSERVATION_API_TOKEN': self.observation_token}

    def check_accepted(self, headers, url=None):
        with self.http.websocket_connect(url or self.url, headers=headers) as socket:
            message = socket.receive_json()
            self.assertEqual(message['type'], 'robot.state')
            self.assertEqual(message['data']['status'], 'offline')
            self.assertFalse(message['data']['position_valid'])
            self.assertNotIn('x', message['data'])

    def check_denied(self, headers, client=None):
        with self.assertRaises(WebSocketDisconnect) as failure:
            with (client or self.http).websocket_connect(self.url, headers=headers):
                self.fail('unexpected WebSocket authorization')
        self.assertEqual(failure.exception.code, 1008)

    def test_native_bearer_without_origin_and_matching_port_with_both_tokens(self):
        bearer = {'Authorization': 'Bearer ' + self.observation_token}
        with patch.dict(os.environ, self.env, clear=True):
            self.check_accepted(bearer)
            self.check_accepted({**bearer, 'Origin': 'http://127.0.0.1:8000',
                                 'X-AGV-Twin-Token': self.native_token})
            self.check_accepted({**bearer, 'Origin': 'http://127.0.0.1',
                                 'X-AGV-Twin-Token': self.native_token},
                                'ws://127.0.0.1:8000/ws/live-digital-twin')
            self.check_denied({})
            self.check_denied({'Origin': 'http://127.0.0.1:8000', 'X-AGV-Twin-Token': self.native_token})

    def test_cross_origin_bad_token_proxy_and_remote_peer_are_denied(self):
        valid = {'Authorization': 'Bearer ' + self.observation_token, 'X-AGV-Twin-Token': self.native_token}
        with patch.dict(os.environ, self.env, clear=True):
            self.check_denied({**valid, 'Origin': 'https://example.invalid'})
            self.check_denied({**valid, 'Origin': 'http://127.0.0.1:9000'})
            self.check_denied({**valid, 'Origin': 'http://127.0.0.1:8000', 'X-AGV-Twin-Token': 'C' * 32})
            self.check_denied({**valid, 'Forwarded': 'for=127.0.0.1'})
            remote = TestClient(self.app, base_url='http://127.0.0.1:8000', client=('192.0.2.3', 31042))
            self.check_denied(valid, client=remote)
        invalid = ' ' * 32
        with patch.dict(os.environ, {**self.env, 'AGV_TWIN_UNREAL_TOKEN': invalid}, clear=True):
            self.check_denied({**valid, 'Origin': 'http://127.0.0.1:8000', 'X-AGV-Twin-Token': invalid})

    def test_unpatched_native_peer_can_observe_only_on_direct_local_optional_auth_mode(self):
        with patch.dict(os.environ, {}, clear=True):
            self.check_accepted({})
            self.check_denied({'Origin': 'http://127.0.0.1:8000'})

    def test_camera_only_patch_and_loss_visible_on_native_websocket(self):
        with patch.dict(os.environ, {'AGV_PASSIVE_PATCH': '1'}, clear=True):
            tracker = JetsonTracking()
            tracker.patch_ready = True
            colors = iter(['yellow', None])
            def read():
                color = next(colors)
                tracker.accept_patch('physical-1', dict(map_id='mat_ssafy_v3@v0', color=color,
                                                         line=True, captured_at=time.time()))
                return {'tracking': tracker.snapshot(True)}
            self.app.state.live_runtime = SimpleNamespace(
                twin=LiveTwin({}), robots={}, operation_logs=SimpleNamespace(source='live'),
                dispatch_enabled=False, practice_camera=read)
            with self.http.websocket_connect(self.url) as socket:
                msg = socket.receive_json()
                self.assertEqual(msg['type'], 'robot.state')
                data = msg['data']
                self.assertTrue(data['position_valid'])
                self.assertEqual((data['agv_id'], data['current_node']), ('AGV_01', 'N06'))
                self.assertEqual((data['x'], data['y']), tracker.layout.xy['N06'])
                self.assertIsNone(data['yaw'])
                self.assertFalse(data['battery_known'])
                invalid = socket.receive_json()['data']
                self.assertFalse(invalid['position_valid'])
                self.assertNotIn('x', invalid)

    def test_no_replay_or_invented_position_during_signal_loss(self):
        with patch.dict(os.environ, {'AGV_PASSIVE_PATCH': '1'}, clear=True):
            projection = TrackingProjection()
            tracker = JetsonTracking()
            tracker.patch_ready = True
            now = time.time()
            tracker.accept_patch('physical-1', dict(map_id='mat_ssafy_v3@v0', color='orange',
                                                     line=False, captured_at=now))
            snap = tracker.snapshot(True)
            self.assertEqual(projection.update(dict(snap, map_id='wrong'), now), [])
            self.assertEqual(projection.update(snap, now)[0]['data']['current_node'], 'N01')
            self.assertEqual(projection.update(snap, now + .1), [])
            expired = projection.update(snap, now + TTL + .01)
            self.assertFalse(expired[0]['data']['position_valid'])
            self.assertEqual(projection.update(None, now + 2), [])


if __name__ == '__main__':
    unittest.main()
