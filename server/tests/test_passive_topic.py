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

    def test_delayed_official_state_cannot_replace_a_fresh_patch(self):
        self.read(color='red')
        state = dict(status='IDLE', last_node='N01', map_id='mat_ssafy_v3@v0', robot_session='boot')
        self.send('agv/physical-1/state', dict(state, ts=1))
        self.send('agv/physical-1/state', dict(state, ts=100.3))
        self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N03')
        self.send('agv/physical-1/state', dict(state, ts=99.9))
        self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N01')

    def test_calibrated_yellow_approach_uses_display_metres_only(self):
        for index, (mm, x) in enumerate(((420, 1.913), (135, 1.628), (80, 1.573))):
            self.wall.return_value = 100 + index
            self.read(color='yellow', approach_mm=mm)
            self.assertEqual(self.tracking()['robots'], [
                dict(robot_id='physical-1', agv_id='AGV_01', current_node='N06', source='patch',
                     x=x, y=0.868, yaw=180.0, approach_mm=mm, captured_at=100 + index)])
        self.assertEqual(self.service.snapshot()['robots'], {})
        self.assertIsNone(self.service.twin_observation('physical-1')['observation'])
        self.send('agv/physical-1/state', dict(status='IDLE', last_node='N01', map_id='mat_ssafy_v3@v0'))
        self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N01')

    def test_lateral_offset_and_interrupted_line_on_calibrated_camera(self):
        for index, (lateral, y) in enumerate(((-120, 0.748), (-40, 0.828), (0, 0.868), (120, 0.988))):
            self.wall.return_value = 100 + index
            self.read(color='yellow', line=False, approach_mm=300, lateral_mm=lateral)
            self.assertEqual(self.tracking()['robots'], [
                dict(robot_id='physical-1', agv_id='AGV_01', current_node='N06', source='patch',
                     x=1.793, y=y, yaw=180.0, approach_mm=300, lateral_mm=lateral, captured_at=100 + index)])
        self.read(color='yellow', line=False, approach_mm=None, captured_at=103.1)
        self.assertEqual(self.tracking()['robots'], [])
        self.assertEqual(self.tracking()['patch_readers'], [dict(robot_id='physical-1', color='yellow', line=False)])

    def test_calibrated_heading_projects_forward_and_right_on_all_patch_colours(self):
        cases = [('orange', 'N01', 0, 0.266, 0.108), ('blue', 'N02', 180, 0.543, 0.908),
                 ('red', 'N03', 0, 0.493, 0.828), ('purple', 'N04', 180, 1.456, 0.188),
                 ('green', 'N05', 180, 1.806, 0.188), ('yellow', 'N06', 0, 1.293, 0.828),
                 ('pink', 'N07', 90, 0.188, 0.308), ('skyblue', 'N08', -90, 1.794, 0.708)]
        for index, (color, node, heading, x, y) in enumerate(cases):
            with self.subTest(color=color):
                self.wall.return_value = 100 + index
                self.read(color=color, heading_deg=heading, approach_mm=200, lateral_mm=40)
                pose, = self.tracking()['robots']
                self.assertEqual((pose['current_node'], pose['x'], pose['y'], pose['yaw']),
                                 (node, x, y, heading))
                self.assertEqual((pose['approach_mm'], pose['lateral_mm']), (200, 40))
        self.assertEqual(self.service.snapshot()['robots'], {})

    def test_heading_requires_the_full_calibration_and_correct_axis_on_agv_01(self):
        base = dict(color='blue', approach_mm=200, lateral_mm=0, heading_deg=0)
        for changes in (dict(robot='physical-2'), dict(color=None), dict(color='pink'),
                        dict(color='skyblue', heading_deg=180), dict(heading_deg=-90),
                        dict(color='yellow', heading_deg=90), dict(heading_deg=False),
                        dict(heading_deg=0.0), dict(heading_deg='0'), dict(heading_deg=None),
                        dict(heading_deg=45), dict(approach_mm=None), dict(lateral_mm=121),
                        dict(approach_mm=79)):
            with self.subTest(changes=changes):
                self.read(**dict(base, **changes))
                self.assertFalse(self.tracking()['patch_readers'])
                self.assertFalse(self.tracking()['robots'])
        for missing in base.keys() - {'color'}:
            with self.subTest(missing=missing):
                self.read(**{k: v for k, v in base.items() if k != missing})
                self.assertFalse(self.tracking()['patch_readers'])
                self.assertFalse(self.tracking()['robots'])

    def test_explicit_unknown_approach_hides_pose_while_legacy_patch_remains_unchanged(self):
        self.read(color='yellow', approach_mm=120)
        self.read(color='yellow', approach_mm=None, captured_at=100.1)
        data = self.tracking()
        self.assertEqual((data['state'], data['robots']), ('waiting', []))
        self.assertEqual(data['patch_readers'], [dict(robot_id='physical-1', color='yellow', line=True)])
        self.read(color='yellow', captured_at=100.2)
        self.assertEqual(self.tracking()['robots'], [
            dict(robot_id='physical-1', agv_id='AGV_01', current_node='N06', source='patch',
                 x=1.493, y=0.868, yaw=None, captured_at=100.2)])

    def test_invalid_approaches_never_fall_back_to_node_position(self):
        for bad in (79, 421, 0, -1, True, 100.0, '100', [], {}):
            with self.subTest(approach=bad):
                self.connect()
                self.read(color='yellow', approach_mm=100)
                self.read(color='yellow', approach_mm=bad, captured_at=100.1)
                self.assertEqual(self.tracking()['robots'], [])
                self.assertEqual(self.tracking()['patch_readers'], [])
        for bad in (dict(robot='physical-2'), dict(color='blue'), dict(extra=0)):
            with self.subTest(context=bad):
                self.read(**{'color': 'yellow', 'approach_mm': 100, 'captured_at': 100.2, **bad})
                self.assertEqual(self.tracking()['robots'], [])
                self.assertEqual(self.tracking()['patch_readers'], [])

    def test_lateral_requires_valid_approach_and_bounded_integer(self):
        for offset in (-121, 121, 5.5, '0', False, None, []):
            with self.subTest(lateral=offset):
                self.read(color='yellow', approach_mm=300, lateral_mm=offset)
                self.assertEqual(self.tracking()['patch_readers'], [])
        self.read(color='yellow', lateral_mm=0)
        self.assertEqual(self.tracking()['patch_readers'], [])
        self.read(color='yellow', approach_mm=None, lateral_mm=0)
        self.assertEqual(self.tracking()['patch_readers'], [])

    def test_approach_uses_mapped_id_and_never_refreshes_expired_or_retained_pose(self):
        with patch.dict(os.environ, AGV_JETSON_01='tank', AGV_JETSON_02='physical-1'):
            self.service = MqttService('localhost', 1883, client=self.client)
        self.connect()
        self.read('physical-1', color='yellow', approach_mm=300)
        self.read('tank', color='yellow', approach_mm=300, retained=True)
        self.assertEqual(self.tracking()['robots'], [])
        self.read('tank', color='yellow', approach_mm=300)
        self.assertEqual(self.tracking()['robots'][0]['agv_id'], 'AGV_01')
        self.clock.return_value += 2
        self.read('tank', color='yellow', approach_mm=300)
        self.assertEqual(self.tracking()['robots'], [])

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
