"""Physical distance projection with fake MQTT and in-memory ASGI events."""
import json
import os
import time
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI

from server.live_api import router
from server.live_risk import LiveRisk
from server.live_twin import LiveTwin, TrackingProjection
from server.mqtt_client import MqttService
from server.tests.test_mqtt_client import FakeClient, message, reason
from server.twin_websocket import router as native_router


class LiveRiskTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'AGV_RISK_PHYSICAL': '1'}, clear=True))
        self.clock = self.enterContext(patch('time.monotonic', return_value=10.))
        self.enterContext(patch('time.time', return_value=100.))
        self.runtime = SimpleNamespace(operation_logs=SimpleNamespace(source='live'),
                                       robots={}, dispatch_enabled=False, twin=LiveTwin({}))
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

    def test_slot_two_requires_its_own_fresh_position_and_distance(self):
        os.environ['AGV_RISK_SLOT'] = '02'
        risk = LiveRisk(self.runtime, self.service, self.tracking)
        self.sample(2)
        self.assertIsNone(risk.update(self.snapshot))
        two = dict(robot_id='physical-2', agv_id='AGV_02', source='patch', x=.466, y=.148,
                   current_node='N01', yaw=None, captured_at=100.)
        snapshot = dict(self.snapshot, robots=self.snapshot['robots'] + [two])
        self.tracking.update(snapshot, 100.)
        self.assertIsNone(risk.update(snapshot))
        self.sample(3, 25.)
        data = risk.update(snapshot)['data']
        self.service.risk_observation.assert_called_with('physical-2')
        self.assertEqual((data['agv_id'], data['x'], data['y'], data['risk']),
                         ('AGV_02', .466, .148, 50))

    def test_slot_two_requires_matching_supervision_and_no_auto_dispatch(self):
        os.environ['AGV_RISK_SLOT'] = '02'
        self.assertIsNone(LiveRisk(self.runtime, self.service, self.tracking, supervised=True).read)
        with patch.dict(os.environ, AGV_TRANSIT_SLOT='02'):
            self.assertIsNotNone(LiveRisk(self.runtime, self.service, self.tracking, supervised=True).read)
        self.runtime.dispatch_enabled = True
        self.assertIsNone(LiveRisk(self.runtime, self.service, self.tracking).read)
        os.environ['AGV_RISK_SLOT'] = '01'
        self.assertIsNotNone(LiveRisk(self.runtime, self.service, self.tracking, supervised=True).read)

    def test_unknown_invalid_expired_or_mismatched_observations(self):
        for rev, (distance, stamp) in enumerate([(None, 10), (15, 9), (15, 11), (199, 10),
                                                (True, 10), (float('nan'), 10), (1.9, 10)], 2):
            self.sample(rev, distance, stamp)
            self.assertIsNone(self.risk.update(self.snapshot))
        for rev, changes in enumerate([dict(captured_at=99.), dict(captured_at=100.1),
                                       dict(robot_id='physical-2'), dict(yaw=float('inf')),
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
        for env in ({'AGV_RISK_PHYSICAL': '0'}, {'AGV_SIM_CONFIG': 'sim'}, {'AGV_LIVE_DEMO': '1'},
                    {'AGV_RISK_SLOT': '2'}, {'AGV_RISK_SLOT': '03'},
                    {'AGV_RISK_SLOT': '02', 'AGV_JETSON_02': 'physical-1'}):
            with patch.dict(os.environ, env):
                self.assertIsNone(LiveRisk(self.runtime, self.service, self.tracking).read)
        self.runtime.operation_logs.source = 'simulation'
        self.assertIsNone(LiveRisk(self.runtime, self.service, self.tracking).read)


class LiveRiskSocketTests(unittest.TestCase):
    def stream(self, app, path, headers):
        # Deliver one WebSocket refresh and disconnect without an asyncio socketpair.
        scope = dict(type='websocket', scheme='ws', path=path, query_string=b'',
                     client=('127.0.0.1', 31042), server=('127.0.0.1', 80),
                     headers=[(b'host', b'127.0.0.1')] +
                             [(k.lower().encode(), v.encode()) for k, v in headers.items()])
        events = iter(('websocket.connect', 'timeout', 'websocket.disconnect'))
        sent = []

        async def receive():
            kind = next(events)
            if kind == 'timeout':
                raise TimeoutError
            return {'type': kind}

        async def send(event):
            sent.append(event)

        async def immediate(awaitable, timeout):
            return await awaitable

        with patch('server.live_api.asyncio.wait_for', new=immediate), self.assertRaises(StopIteration):
            app(scope, receive, send).send(None)
        self.assertEqual(sent[0]['type'], 'websocket.accept')
        return [json.loads(event['text']) for event in sent[1:]]

    def test_native_socket_matches_slot_two_mqtt_distance_and_camera(self):
        token = 'T' * 32
        settings = dict(AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT='02', AGV_JETSON_02='jetson.two',
                        AGV_PASSIVE_PATCH='1', AGV_MAP_TRACKING='1', AGV_TWIN_UNREAL_TOKEN=token)
        self.enterContext(patch.dict(os.environ, settings, clear=True))
        app = FastAPI()
        app.include_router(native_router)
        client = FakeClient()
        service = app.state.mqtt_service = MqttService('localhost', 1883, client=client)
        client.on_connect(client, None, None, reason(), None)
        client.on_subscribe(client, None, 17, [reason() for _ in client.subscriptions[0]], None)

        def send(topic, payload):
            client.on_message(client, None, message(topic, payload))

        def camera():
            if service.vision_snapshot()['tracking']['robots']:
                return {}
            send('vision/jetson/jetson.two/patch', dict(map_id='mat_ssafy_v3@v0', color='orange',
                                                        line=True, captured_at=time.time()))
            send('agv/jetson.two/risk_sensor', {'distance_cm': '35'})
            send('agv/physical-1/risk_sensor', {'distance_cm': '8'})
            return service.vision_snapshot()

        app.state.live_runtime = SimpleNamespace(twin=LiveTwin({}), robots={}, dispatch_enabled=False,
            practice_camera=camera, operation_logs=SimpleNamespace(source='live'))
        state, risk, stale = self.stream(app, '/ws/digital-twin',
                                       {'Origin': 'http://127.0.0.1', 'X-AGV-Twin-Token': token})
        self.assertEqual((state['type'], state['data']['current_node']), ('robot.state', 'N01'))
        self.assertEqual(risk, dict(type='robot.risk', schema_version='1.0',
            data=dict(agv_id='AGV_02', x=.466, y=.148, yaw=None, source='ultrasonic',
                      distance_cm=35., risk=25, status='LOW')))
        self.assertFalse(stale['data']['position_valid'])

    def test_supervised_slot_two_uses_only_the_station_position(self):
        token = 'T' * 32
        self.enterContext(patch.dict(os.environ, dict(AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT='02',
            AGV_TRANSIT_SLOT='02', AGV_JETSON_02='physical-2', AGV_TWIN_UNREAL_TOKEN=token), clear=True))
        app = FastAPI()
        app.include_router(native_router)
        row = dict(id='AGV_02', link='ONLINE', age=.05, status='MOVING', node='N07',
                   position=dict(x=.45, y=.148, yaw=0.))
        last = dict(map_id='mat_ssafy_v3@v0', last_node='N07', next_node='N01', status='MOVING',
                    pose=dict(x=450., y=148., th=0.), edge=['N07', 'N01'], progress=.5, hold_ready=True)
        report = dict(robot=row, broker=True, editor=True, last=last, phase='TO_D01', captured_at=time.time() - .05)
        app.state.field_station = SimpleNamespace(base='agv/physical-2/', status_snapshot=MagicMock(
            side_effect=[report, dict(report, broker=False)]))
        service = app.state.mqtt_service = MagicMock()
        service.risk_observation.side_effect = [None, dict(revision=1, distance=15., received_at=time.monotonic()), None]
        camera = MagicMock(side_effect=AssertionError('must not use Pi pose'))
        app.state.live_runtime = SimpleNamespace(twin=LiveTwin({}), robots={}, dispatch_enabled=False,
            practice_camera=camera, operation_logs=SimpleNamespace(source='live'))
        state, risk, stale = self.stream(app, '/ws/digital-twin',
                                       {'Origin': 'http://127.0.0.1', 'X-AGV-Twin-Token': token})
        self.assertEqual((state['type'], risk['type']), ('robot.state', 'robot.risk'))
        self.assertEqual(state['data']['agv_id'], 'AGV_02')
        for key in ('agv_id', 'x', 'y', 'yaw'):
            self.assertEqual(risk['data'][key], state['data'][key])
        self.assertFalse(stale['data']['position_valid'])
        service.risk_observation.assert_called_with('physical-2')
        camera.assert_not_called()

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
        state, risk, stale = self.stream(app, '/ws/live-digital-twin', {'Authorization': 'Bearer ' + token})
        self.assertEqual(state['type'], 'robot.state')
        self.assertEqual((risk['type'], risk['data']['distance_cm']), ('robot.risk', 35.))
        self.assertFalse(stale['data']['position_valid'])
