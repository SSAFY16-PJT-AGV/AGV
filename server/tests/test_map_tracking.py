"""Exercise the Jetson → MQTT → web and twin observation path without hardware."""
import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

from fastapi import Request, WebSocket

from server.control import status, vision_socket
from server.main import app
from server.mqtt_client import MqttService
from server.tests.test_mqtt_client import FakeClient, message, reason
from server.tests.test_n02_vision import TOPIC, frame


class MapTrackingTests(unittest.TestCase):
    def setUp(self):
        env = dict(AGV_MAP_TRACKING='1', AGV_N02_CAMERA='1', AGV_RISK_SENSOR='0')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.client = FakeClient()
        self.service = MqttService('localhost', 1883, client=self.client)
        self.connect()

    def connect(self, deny_shelf=False):
        self.client.on_connect(self.client, None, None, reason(), None)
        codes = [reason(), reason(), reason(deny_shelf)]
        self.client.on_subscribe(self.client, None, 17, codes, None)

    def deliver(self, topic, data, retained=False):
        self.client.on_message(self.client, None, message(topic, data, retained))

    def state(self, robot='physical-1', retained=False, **values):
        # The Jetson reports the last confirmed patch even without a pose.
        payload = dict(status='IDLE', map_id='mat_ssafy_v3@v0', last_node='N01',
                       edge=None, next_node=None, progress=None, pose=None)
        self.deliver(f'agv/{robot}/state', dict(payload, **values), retained)

    def tracking(self):
        return self.service.vision_snapshot()['tracking']

    def test_existing_topics_only_and_opt_in(self):
        self.assertEqual(self.client.subscriptions,
                         [[('agv/+/state', 0), ('agv/+/conn', 1), (TOPIC, 1)]])
        self.assertEqual(self.tracking()['state'], 'waiting')
        os.environ.pop('AGV_MAP_TRACKING')
        other = MqttService('localhost', 1883, client=FakeClient())
        self.assertNotIn('tracking', other.vision_snapshot())

    def test_custom_jetson_ids_work_without_a_shelf_camera(self):
        os.environ.update(AGV_N02_CAMERA='0', AGV_JETSON_01='tank-a', AGV_JETSON_02='tank-b')
        self.client = FakeClient()
        self.service = MqttService('localhost', 1883, client=self.client)
        self.client.on_connect(self.client, None, None, reason(), None)
        self.client.on_subscribe(self.client, None, 17, [reason(), reason()], None)
        self.state()
        self.state('tank-b')
        robot, = self.tracking()['robots']
        self.assertEqual((robot['robot_id'], robot['agv_id']), ('tank-b', 'AGV_02'))
        for invalid in ('tank-a', 'sim-r2', 'bad/id'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                os.environ['AGV_JETSON_02'] = invalid
                MqttService('localhost', 1883, client=FakeClient())

    def test_one_click_slot_01_can_use_physical_2_without_a_duplicate_default(self):
        os.environ.update(AGV_JETSON_01='physical-2', AGV_PASSIVE_PATCH='0', AGV_RISK_PHYSICAL='1')
        self.client = FakeClient()
        self.service = MqttService('localhost', 1883, client=self.client)
        self.client.on_connect(self.client, None, None, reason(), None)
        self.client.on_subscribe(self.client, None, 17, [reason()] * 4, None)
        self.state('physical-1')
        self.state('physical-2')
        robot, = self.tracking()['robots']
        self.assertEqual((robot['robot_id'], robot['agv_id']), ('physical-2', 'AGV_01'))
        self.assertIn(('agv/physical-2/risk_sensor', 0), self.client.subscriptions[0])
        os.environ['AGV_JETSON_02'] = 'physical-2'
        with self.assertRaises(ValueError):
            MqttService('localhost', 1883, client=FakeClient())

    def test_last_node_without_pose_and_server_receipt_time(self):
        before = time.time()
        self.state()
        after = time.time()
        tracking = self.tracking()
        self.assertEqual((tracking['map_id'], tracking['state']), ('warehouse_01', 'live'))
        robot, = tracking['robots']
        received = robot['captured_at']
        self.assertLessEqual(before - 0.001, received)
        self.assertLessEqual(received, after + 0.001)
        self.assertEqual(robot, dict(agv_id='AGV_01', robot_id='physical-1',
                                     current_node='N01', source='node', captured_at=received,
                                     x=0.466, y=0.148, yaw=None))
        robot['x'] = 99
        self.assertEqual(self.tracking()['robots'][0]['x'], 0.466)

    def test_jetson_millimetres_and_legacy_patch_are_mapped_separately(self):
        self.state(status='WAITING', ts=time.time(), robot_session='boot-1',
                   pose=dict(x=466, y=148, th=0, src='node'))
        self.state('physical-2', map_id='mat_ssafy_v2@v0', last_node='P_blue')
        robots = {r['agv_id']: r for r in self.tracking()['robots']}
        self.assertEqual(set(robots), {'AGV_01', 'AGV_02'})
        first, second = robots['AGV_01'], robots['AGV_02']
        self.assertEqual((first['x'], first['y'], first['source']), (0.466, 0.148, 'node'))
        self.assertEqual((second['robot_id'], second['current_node'], second['source']),
                         ('physical-2', 'N02', 'patch'))
        self.assertEqual((second['x'], second['y']), (0.343, 0.868))

    def test_progress_uses_twin_geometry_instead_of_raw_jetson_pose(self):
        self.state(status='MOVING', edge=['N01', 'J02'], next_node='J02', progress=0.5,
                   pose=dict(x=630.7, y=148.2, th=0, src='interp'))
        robot, = self.tracking()['robots']
        self.assertEqual(robot['source'], 'pose')
        self.assertAlmostEqual(robot['x'], (0.466 + 0.8135) / 2, places=5)
        self.assertAlmostEqual(robot['y'], 0.148)
        self.assertAlmostEqual(robot['yaw'], 0.0)

    def test_patch_and_destination_ids_for_all_six_legacy_colors(self):
        colors = ('orange', 'blue', 'red', 'purple', 'green', 'yellow')
        for i, color in enumerate(colors, 1):
            for prefix, node_type in (('P_', 'N'), ('D_P_', 'D')):
                with self.subTest(color=color, prefix=prefix):
                    self.state(map_id='mat_ssafy_v2@v0', last_node=prefix + color)
                    robot, = self.tracking()['robots']
                    self.assertEqual(robot['current_node'], f'{node_type}{i:02d}')

    def test_curved_twin_edge_tracks_direction_and_shape(self):
        # The central segment is 4 cm to the right of both endpoints.
        for start, end, yaw in [('J02', 'J07', 90), ('J07', 'J02', -90)]:
            with self.subTest(start=start):
                self.state(status='MOVING', last_node=start, edge=[start, end],
                           next_node=end, progress=0.5)
                robot, = self.tracking()['robots']
                self.assertEqual(robot['source'], 'pose')
                self.assertAlmostEqual(robot['x'], 0.8535)
                self.assertAlmostEqual(robot['y'], 0.508)
                self.assertAlmostEqual(robot['yaw'], yaw)

    def test_unconfirmed_ids_retained_reports_and_online_alone_have_no_pose(self):
        self.state('sim-r1')
        self.state('physical-3')
        self.state(retained=True)
        self.deliver('agv/physical-1/conn', b'online')
        self.assertEqual(self.tracking()['robots'], [])

    def test_unknown_map_or_node_replaces_previous_position(self):
        for changes in (dict(map_id='mat_ssafy_v3@v1'), dict(last_node='N09'),
                        dict(map_id='mat_ssafy_v2@v0', last_node='X1'),
                        dict(last_node=None), dict(status='ERROR')):
            with self.subTest(changes=changes):
                self.state()
                self.assertEqual(len(self.tracking()['robots']), 1)
                self.state(**changes)
                self.assertEqual(self.tracking()['robots'], [])

    def test_malformed_and_impossible_legs_clear_only_the_affected_robot(self):
        self.state('physical-2', last_node='N08')
        leg = dict(edge=['N01', 'J02'], next_node='J02', progress=0.5)
        for invalid in (dict(progress=True), dict(progress=-0.1), dict(progress=1.1),
                        dict(edge=['N01', 'J06'], next_node='J06'), dict(next_node='N04'),
                        dict(pose=dict(x=466, y=148, th=181, src='node'))):
            with self.subTest(invalid=invalid):
                self.state()
                self.state(status='MOVING', **dict(leg, **invalid))
                remaining, = self.tracking()['robots']
                self.assertEqual(remaining['robot_id'], 'physical-2')

    def test_bad_json_hides_the_pose_without_altering_shelf_counts(self):
        self.deliver(TOPIC, frame())
        for invalid in (b'{', b'[]', b'{"x":NaN}', b'{"x":1,"x":2}', b'x' * 262145):
            with self.subTest(invalid=invalid[:30]):
                self.state()
                self.deliver('agv/physical-1/state', invalid)
                self.assertEqual(self.tracking()['robots'], [])
                self.assertEqual(self.service.vision_snapshot()['counts'], [2, 0, 0, 1])

    def test_late_and_duplicate_reports_do_not_refresh_a_session(self):
        with patch('time.time', return_value=100) as wall, \
                patch('server.mqtt_client.time.monotonic', return_value=10) as clock:
            self.state(robot_session='boot-1', ts=100)
            clock.return_value = 11.1
            wall.return_value = 101.1
            self.state(robot_session='boot-1', ts=99, last_node='N02')
            self.state(robot_session='boot-1', ts=100)
            self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N01')
            clock.return_value = 11.3
            wall.return_value = 101.3
            self.assertEqual(self.tracking()['robots'], [])
            self.state(robot_session='boot-2', ts=101.3, last_node='N02')
            self.assertEqual(self.tracking()['robots'][0]['current_node'], 'N02')

    def test_sender_timestamp_controls_age_and_expiry(self):
        with patch('time.time', return_value=100), patch('time.monotonic', return_value=10) as clock:
            self.state(ts=98.7)
            self.state(ts=100.3)
            self.assertEqual(self.tracking()['robots'], [])
            self.state(ts=99.5)
            self.assertEqual(self.tracking()['robots'][0]['captured_at'], 99.5)
            clock.return_value = 10.6
            self.assertEqual(len(self.tracking()['robots']), 1)
            clock.return_value = 10.8
            self.assertEqual(self.tracking()['robots'], [])

    def test_offline_and_broker_disconnect_hide_poses(self):
        self.state()
        self.deliver('agv/physical-1/conn', b'offline')
        self.assertEqual(self.tracking()['robots'], [])
        self.state('physical-2', last_node='D01')
        robot, = self.tracking()['robots']
        self.assertEqual((robot['current_node'], robot['y']), ('D01', 0.0))
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.assertEqual(self.tracking()['robots'], [])
        self.connect()
        self.assertEqual(self.tracking()['robots'], [])

    def test_independent_monotonic_pose_expiry(self):
        with patch('server.mqtt_client.time.monotonic', return_value=10) as clock:
            self.state()
            clock.return_value = 11.1
            self.state('physical-2', last_node='J02')
            self.assertEqual(len(self.tracking()['robots']), 2)
            clock.return_value = 11.3
            self.deliver('agv/physical-1/conn', b'online')
            robot, = self.tracking()['robots']
            self.assertEqual((robot['robot_id'], robot['x']), ('physical-2', 0.8135))
            clock.return_value = 12.4
            self.assertEqual(self.tracking()['robots'], [])
            self.assertEqual(self.tracking()['state'], 'stale')

    def test_shelf_and_vehicle_tracking_fail_independently(self):
        self.deliver(TOPIC, frame())
        self.assertEqual(self.tracking()['robots'], [])
        self.state()
        current = self.tracking()
        self.assertEqual(current['state'], 'live')
        self.deliver(TOPIC, b'{')
        self.assertEqual(self.service.vision_snapshot()['state'], 'invalid')
        self.assertEqual(self.tracking(), current)
        self.connect(deny_shelf=True)
        self.state()
        self.assertEqual(self.service.vision_snapshot()['state'], 'disconnected')
        self.assertEqual(self.tracking()['state'], 'live')

    def test_dashboard_and_unreal_socket_receive_the_same_observation(self):
        self.state()
        scope = dict(app=app, type='websocket', scheme='ws', path='/ws/vision/n02',
                     client=('127.0.0.1', 12500), server=('127.0.0.1', 8788),
                     headers=[(b'host', b'127.0.0.1:8788'), (b'origin', b'http://127.0.0.1'),
                              (b'x-agv-vision-client', b'unreal-n02')])
        events = []
        incoming = iter([{'type': 'websocket.connect'}, {'type': 'websocket.disconnect', 'code': 1000}])

        async def receive():
            return next(incoming)

        async def send(event):
            events.append(event)

        with patch.dict(app.state._state, mqtt_service=self.service, vision_peers=set()):
            request = Request(dict(scope, type='http', scheme='http', path='/control/status'))
            dashboard = json.loads(status(request).body)
            asyncio.run(vision_socket(WebSocket(scope, receive, send)))
            self.assertFalse(app.state.vision_peers)
        payload = json.loads(events[1]['text'])
        self.assertEqual(payload['type'], 'vision.observation')
        self.assertEqual(payload['data']['tracking'], dashboard['vision']['tracking'])
        self.assertEqual(payload['data']['tracking']['state'], 'live')
