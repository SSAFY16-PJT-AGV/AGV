"""Camera-only patch observations must never enter official robot telemetry."""
import os
import unittest
from unittest.mock import patch

from server.mqtt_client import MqttService
from server.tests.test_mqtt_client import FakeClient, message, reason
from server.tools.pi_control import observation_env


class PassiveTopicTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, dict(AGV_MAP_TRACKING='1', AGV_PASSIVE_PATCH='1',
                                                     AGV_N02_CAMERA='1'), clear=True))
        self.wall = self.enterContext(patch('time.time', return_value=100))
        self.clock = self.enterContext(patch('time.monotonic', return_value=10))
        self.client = FakeClient()
        self.service = MqttService('localhost', 1883, client=self.client)
        self.connect()

    def connect(self, deny_patch=False):
        self.client.on_connect(self.client, None, None, reason(), None)
        codes = [reason(), reason(), reason(), reason(deny_patch)]
        self.client.on_subscribe(self.client, None, 17, codes, None)

    def send(self, topic, data, retained=False):
        self.client.on_message(self.client, None, message(topic, data, retained))

    def read(self, robot='physical-1', retained=False, **changes):
        data = dict(map_id='mat_ssafy_v3@v0', color='blue', line=True, captured_at=self.wall())
        self.send(f'vision/jetson/{robot}/patch', dict(data, **changes), retained)

    def tracking(self):
        return self.service.vision_snapshot()['tracking']

    def test_optional_subscription_and_launcher(self):
        self.assertEqual(self.client.subscriptions[0][-1], ('vision/jetson/+/patch', 0))
        settings = dict(AGV_JETSON_01='tank-one', AGV_JETSON_02='tank-two', MQTT_PORT='1')
        with patch('server.tools.pi_control.dotenv_values', return_value=settings):
            env = observation_env()
        self.assertEqual((env['AGV_MAP_TRACKING'], env['AGV_PASSIVE_PATCH']), ('1', '1'))
        self.assertEqual((env['AGV_JETSON_01'], env['AGV_JETSON_02']), ('tank-one', 'tank-two'))
        self.assertNotEqual(env['MQTT_PORT'], '1')
        for disabled in ('AGV_MAP_TRACKING', 'AGV_PASSIVE_PATCH'):
            with patch.dict(os.environ, {disabled: '0'}):
                client = FakeClient()
                service = MqttService('localhost', 1883, client=client)
                client.on_connect(client, None, None, reason(), None)
                self.assertNotIn(('vision/jetson/+/patch', 0), client.subscriptions[0])
                self.assertNotIn('patch_readers', service.vision_snapshot().get('tracking', {}))

    def test_passive_reader_and_line_only_observation_do_not_create_a_robot(self):
        self.read()
        robot, = self.tracking()['robots']
        self.assertEqual(robot, dict(robot_id='physical-1', agv_id='AGV_01', source='patch',
                                     x=0.343, y=0.868, yaw=None, current_node='N02', captured_at=100))
        self.read(color=None, captured_at=100.1)
        data = self.tracking()
        self.assertEqual((data['state'], data['robots']), ('waiting', []))
        self.assertEqual(data['patch_readers'], [dict(robot_id='physical-1', color=None, line=True)])
        self.assertEqual(self.service.snapshot()['robots'], {})
        self.assertIsNone(self.service.twin_observation('physical-1')['observation'])

    def test_independent_readers_and_official_position_priority(self):
        self.read()
        self.read('physical-2', color='skyblue', line=False)
        self.send('agv/physical-1/state', dict(status='IDLE', last_node='N01', map_id='mat_ssafy_v3@v0'))
        before = self.service.snapshot()
        self.read(color='green', captured_at=100.1)
        self.assertEqual(self.service.snapshot(), before)
        self.assertEqual(len(self.tracking()['patch_readers']), 2)
        self.assertEqual([(p['robot_id'], p['current_node']) for p in self.tracking()['robots']],
                         [('physical-1', 'N01'), ('physical-2', 'N08')])
        self.send('agv/physical-1/conn', b'offline')
        self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N05')

    def test_expiry_out_of_order_and_replay_after_loss(self):
        self.read(captured_at=99.2)
        self.clock.return_value = 10.3
        self.read(captured_at=99.2, color='pink')
        self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N02')
        self.clock.return_value = 10.5
        self.assertEqual(self.tracking()['patch_readers'], [])
        self.assertEqual(self.tracking()['robots'], [])
        self.read(color=None)
        self.read(captured_at=99.9)
        self.assertEqual(self.tracking()['robots'], [])

    def test_invalid_input_drops_patch(self):
        for bad in (dict(color='cyan'), dict(line=1), dict(color=[]), dict(extra=1),
                    dict(map_id='mat_ssafy_v2@v0'), dict(captured_at=False),
                    dict(captured_at=98), dict(captured_at=100.3), dict(captured_at=float('nan'))):
            self.connect()
            self.read()
            self.read(**bad)
            if bad.get('captured_at') == 98:
                # An older packet must not overwrite a newer valid pose.
                self.assertEqual(len(self.tracking()['robots']), 1)
                self.connect()
                self.read(**bad)
            self.assertEqual(self.tracking()['patch_readers'], [], bad)
            self.assertEqual(self.tracking()['robots'], [], bad)

    def test_clear_on_disconnect_and_ignore_unauthorized_or_retained_reports(self):
        self.read('sim-r1')
        self.read('physical-3')
        self.read(retained=True)
        self.assertEqual(self.tracking()['patch_readers'], [])
        self.read()
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.assertEqual(self.tracking()['robots'], [])
        self.connect(deny_patch=True)
        self.read()
        self.assertEqual(self.tracking()['patch_readers'], [])
        self.assertTrue(self.service.snapshot()['ready'])
        self.assertEqual(self.service.vision_snapshot()['state'], 'waiting')
