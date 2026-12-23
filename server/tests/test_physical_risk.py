"""Physical distance observations using only a fake MQTT client."""
import os
import unittest
from unittest.mock import Mock, patch

from server.mqtt_client import MqttService
from server.tests.test_mqtt_client import FakeClient, message, reason
from server.tests.test_n02_vision import TOPIC, frame
from server.tools.pi_control import observation_env


class PhysicalRiskTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.client = FakeClient()

    def connect(self, **settings):
        os.environ.update(settings)
        self.service = MqttService('localhost', 1883, client=self.client)
        self.client.on_connect(self.client, None, None, reason(), None)
        topics = self.client.subscriptions[-1]
        self.client.on_subscribe(self.client, None, 17, [reason() for _ in topics], None)
        self.assertTrue(self.service.snapshot()['ready'])
        return topics

    def send(self, robot='physical-1', value='12.3', retained=False):
        self.client.on_message(self.client, None, message(
            f'agv/{robot}/risk_sensor', {'distance_cm': value}, retained))
        return self.service.risk_observation(robot)

    def test_opt_in_and_simulation_are_isolated(self):
        self.assertEqual(len(self.connect()), 2)
        self.assertIsNone(self.send())
        self.assertEqual(self.connect(AGV_RISK_SENSOR='1')[-1], ('agv/+/risk_sensor', 0))
        self.assertIsNone(self.send())
        self.assertEqual(self.send('sim-r1')['distance'], 12.3)
        topics = self.connect(AGV_RISK_PHYSICAL='1', AGV_JETSON_01='jetson.one')
        self.assertEqual(topics[2:], [('agv/jetson.one/risk_sensor', 0)])
        for robot in ('physical-1', 'physical-2', 'sim-r1', 'jetson.one/sub'):
            self.assertIsNone(self.send(robot))
        self.assertEqual(self.send('jetson.one')['distance'], 12.3)

    def test_reject_invalid_or_wildcard_jetson_ids(self):
        for name in ('+', '#', '', 'other/id', 'sim-r1'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.connect(AGV_RISK_PHYSICAL='1', AGV_JETSON_01=name)
        self.assertEqual(self.client.subscriptions, [])

    def test_one_click_keeps_async_reconnect_and_default_slot(self):
        os.environ.update(AGV_RISK_PHYSICAL='1', AGV_FIELD_SESSION='1')
        self.client.connect_async = Mock()
        self.client.reconnect_delay_set = Mock()
        self.service = MqttService('127.0.0.1', 11883, client=self.client).start()
        self.addCleanup(self.service.stop)
        self.client.reconnect_delay_set.assert_called_once_with(1, 5)
        self.client.connect_async.assert_called_once_with('127.0.0.1', 11883, keepalive=15)
        for distance in ('10', '30'):
            self.client.on_connect(self.client, None, None, reason(), None)
            topics = self.client.subscriptions[-1]
            self.assertEqual(topics[2:], [('agv/physical-1/risk_sensor', 0)])
            self.client.on_subscribe(self.client, None, 17, [reason() for _ in topics], None)
            self.assertEqual(self.send(value=distance)['distance'], float(distance))
            self.client.on_disconnect(self.client, None, None, reason(), None)
            self.assertIsNone(self.service.risk_observation('physical-1'))

    def test_slot_two_requires_opt_in_and_uses_only_its_mapped_topic(self):
        self.assertEqual(len(self.connect(AGV_RISK_SLOT='02')), 2)
        self.assertIsNone(self.send('physical-2'))
        topics = self.connect(AGV_RISK_PHYSICAL='1', AGV_RISK_SENSOR='1', AGV_JETSON_02='jetson.two')
        self.assertEqual(topics[2:], [('agv/jetson.two/risk_sensor', 0)])
        for robot in ('physical-1', 'physical-2', 'sim-r1', 'jetson.two/sub'):
            self.assertIsNone(self.send(robot))
        self.assertIsNone(self.send('jetson.two', retained=True))
        self.assertEqual(self.send('jetson.two')['distance'], 12.3)
        self.assertEqual(self.service.snapshot()['robots'], {})
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.assertIsNone(self.send('jetson.two'))

    def test_invalid_slot_or_mapping_never_falls_back_to_a_wildcard(self):
        for slot in ('', '2', ' 02', '03', '+', '#'):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                self.connect(AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT=slot, AGV_RISK_SENSOR='1')
        for name in ('physical-1', 'other/id', 'sim-r1', '+', ''):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.connect(AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT='02', AGV_JETSON_02=name)
        for mapping in ({'one': 'AGV_01'}, {'one': 'AGV_02', 'two': 'AGV_02'}):
            with patch('server.mqtt_client.robot_mapping', return_value=mapping), self.assertRaises(ValueError):
                self.connect(AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT='02')
        self.assertEqual(self.client.subscriptions, [])

    def test_denied_slot_two_subscription_never_accepts_distances(self):
        self.connect(AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT='02')
        self.client.on_connect(self.client, None, None, reason(), None)
        self.assertIsNone(self.send('physical-2'))
        codes = [reason(), reason(), reason(failure=True)]
        self.client.on_subscribe(self.client, None, 17, codes, None)
        self.assertFalse(self.service.snapshot()['ready'])
        self.assertIsNone(self.send('physical-2'))

    def test_filter_retained_reset_and_disconnect(self):
        self.assertEqual(self.connect(AGV_RISK_PHYSICAL='1')[2:], [('agv/physical-1/risk_sensor', 0)])
        self.assertIsNone(self.send(retained=True))
        self.assertEqual(self.send(value='10')['distance'], 10)
        self.assertEqual(self.send(value='20')['distance'], 15)
        for value in ('UNKNOWN', 12.3, '199', 'nan'):
            self.assertIsNone(self.send(value=value)['distance'])
        self.assertEqual(self.send(value='20')['distance'], 20)
        self.assertEqual(self.service.snapshot()['robots'], {})
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.assertIsNone(self.send())

    def test_camera_patch_and_robot_state_share_the_receiver(self):
        topics = self.connect(AGV_RISK_PHYSICAL='1', AGV_N02_CAMERA='1',
                              AGV_MAP_TRACKING='1', AGV_PASSIVE_PATCH='1')
        self.assertEqual(topics, [('agv/+/state', 0), ('agv/+/conn', 1),
                                  ('agv/physical-1/risk_sensor', 0), (TOPIC, 1),
                                  ('vision/jetson/+/patch', 0)])
        self.client.on_message(self.client, None, message(TOPIC, frame()))
        self.client.on_message(self.client, None, message('agv/physical-1/state',
            dict(status='IDLE', map_id='mat_ssafy_v3@v0', last_node='N01')))
        self.assertEqual(self.send()['distance'], 12.3)
        camera = self.service.vision_snapshot()
        self.assertEqual(camera['state'], 'live')
        self.assertEqual(camera['tracking']['robots'][0]['current_node'], 'N01')

    def test_launcher_forwards_only_explicit_physical_risk(self):
        os.environ['AGV_RISK_SENSOR'] = '1'
        with patch('server.tools.pi_control.dotenv_values', return_value={}) as dotenv:
            self.assertNotIn('AGV_RISK_PHYSICAL', observation_env())
            os.environ['AGV_RISK_PHYSICAL'] = '1'
            self.assertEqual(observation_env()['AGV_RISK_PHYSICAL'], '1')
            self.assertNotIn('AGV_RISK_SENSOR', observation_env())
            dotenv.return_value = {'AGV_RISK_PHYSICAL': '1'}
            os.environ['AGV_RISK_PHYSICAL'] = '0'
            self.assertNotIn('AGV_RISK_PHYSICAL', observation_env())
            del os.environ['AGV_RISK_PHYSICAL']
            self.assertEqual(observation_env()['AGV_RISK_PHYSICAL'], '1')
