import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from server.control import status
from server.tests.test_robot_observation_access import call


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_port_requires_matching_origin(self):
        from server.tests.test_order_demo_app import request
        from server.order_demo_app import app
        host = '127.0.0.1:8787'
        env = dict(AGV_ORDER_ACTION_SOURCE='synthetic', AGV_SYNTHETIC_HTTP_PORT='8787')
        with patch.dict(os.environ, env), patch.dict(app.state._state, demo=Mock()):
            self.assertEqual((await request('GET', '/order-demo/', host=host))[0], 200)
            self.assertEqual((await request('GET', '/order-demo/'))[0], 403)
            response = await request('POST', '/order-demo/api/orders',
                                     {'pickup_node': 'A', 'destination_node': 'B'},
                                     origin='http://127.0.0.1:8000', host=host)
            self.assertEqual(response[0], 403)

    async def test_local_observation_policy(self):
        with patch.dict(os.environ, {'AGV_OBSERVATION_API_TOKEN': 'x' * 32}):
            for path in ('/control/map', '/control/status'):
                self.assertEqual((await call(path))[0], 401)
                self.assertEqual((await call(path, client='192.0.2.10'))[0], 403)

    def test_only_fresh_mapped_live_positions(self):
        service = Mock()
        service.snapshot.return_value = dict(robots={}, connected=True, ready=True)
        state = dict(map_id='twin-validation-v1', pose=dict(x=100, y=220, th=45),
                     status='MOVING', battery=0.8, last_node='J01')
        observation = dict(state=state, state_received_live=True)
        sample = dict(connected=True, ready=True, received_at=10, observation=observation)
        service.twin_observation.return_value = sample
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mqtt_service=service)))

        def robot():
            return json.loads(status(request).body)['robots'][0]

        env = dict(AGV_TWIN_WEBSOCKET='1', AGV_TWIN_ROBOT_ID='sim-r1',
                   AGV_TWIN_POSE_MAP_ID='twin-validation-v1')
        with patch.dict(os.environ, env, clear=True), patch('server.control.time.monotonic', return_value=10.2):
            self.assertEqual(robot()['position']['y'], 0.22)
            sample['received_at'] = 8
            self.assertIsNone(robot()['position'])
            sample['received_at'] = 10
            observation['state_received_live'] = False
            self.assertEqual(robot()['state'], {})
            observation['state_received_live'] = True
            state['map_id'] = 'other'
            self.assertIsNone(robot()['position'])
            sample['connected'] = False
            self.assertFalse(robot()['fresh'])

    def test_live_native_peers_are_distinct_from_legacy_observation_peers(self):
        class Service:
            def snapshot(self):
                return dict(robots={}, connected=True, ready=True)

            def vision_snapshot(self):
                return {'shelf_id': 'N02', 'state': 'waiting'}

        state = SimpleNamespace(mqtt_service=Service(), twin_peers={1, 2}, vision_peers={3})
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        with patch.dict(os.environ, {}, clear=True):
            legacy = json.loads(status(request).body)
            self.assertFalse(legacy['enabled'])
            self.assertFalse(legacy['live_twin_enabled'])
            self.assertEqual(legacy['vision_peers'], 1)
            state.live_runtime = SimpleNamespace(snapshot=lambda: {'mqtt': {'connected': False, 'ready': False},
                                                                   'dispatch_enabled': True})
            actual = json.loads(status(request).body)
            self.assertFalse(actual['enabled'], 'preserve the existing simulation mapping flag')
            self.assertTrue(actual['live_twin_enabled'])
            self.assertEqual((actual['peers'], actual['vision_peers']), (2, 1))
            self.assertTrue(actual['ready'], 'retain independent legacy observer readiness')
            self.assertFalse(actual['live']['mqtt']['ready'], 'native dispatch has its own transport status')
