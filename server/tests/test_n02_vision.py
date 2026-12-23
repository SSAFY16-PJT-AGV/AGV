"""Exercise the optional N02 observation stream without hardware or a broker."""
import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

from server.main import app
from server.mqtt_client import MqttService
from server.tests.test_mqtt_client import FakeClient, message, reason


TOPIC = 'vision/markers/N02'


def frame(**changes):
    data = dict(shelf_id='N02', online=True, captured_at=time.time(), fps=24,
                markers=[dict(id=i, px=px) for i, px in
                         [(5, 40), (6, 39.9), (7, 51), (7, 49), (30, None), (30, 9), (33, 22)]])
    return dict(data, **changes)


class N02VisionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'AGV_N02_CAMERA': '1', 'AGV_RISK_SENSOR': '0'}))
        os.environ.pop('AGV_OBSERVATION_API_TOKEN', None)
        self.client = FakeClient()
        self.service = MqttService('localhost', 1883, client=self.client)
        self.connect()

    def connect(self, denied=False):
        self.client.on_connect(self.client, None, None, reason(), None)
        self.client.on_subscribe(self.client, None, 17, [reason(), reason(), reason(denied)], None)

    def deliver(self, payload, retained=False):
        self.client.on_message(self.client, None, message(TOPIC, payload, retained))

    def assert_unavailable(self, state):
        self.assertEqual(self.service.vision_snapshot(),
                         dict(shelf_id='N02', state=state, slots=[], counts=[], fps=None))

    def test_opt_in_subscription_and_marker_quality(self):
        self.assertEqual(self.client.subscriptions[0][-1], (TOPIC, 1))
        self.assert_unavailable('waiting')
        self.deliver(frame(), retained=True)
        self.assert_unavailable('waiting')
        self.deliver(frame())
        self.assertEqual(self.service.vision_snapshot(),
                         dict(shelf_id='N02', state='live', slots=['ok', 'small', 'duplicate', 'missing'],
                              counts=[2, 0, 0, 1], fps=24))
        self.assertEqual(self.service.snapshot()['robots'], {})
        self.deliver(frame(markers=[dict(id=5, px=None)]))
        self.assertEqual(self.service.vision_snapshot()['slots'][0], 'unknown')
        self.deliver(frame(online=False, fps=None, markers=[]))
        self.assert_unavailable('offline')

    def test_invalid_frame_clears_previous_counts(self):
        for payload in (b'{', b'a' * 8193, frame(shelf_id='N03'), frame(fps=True),
                        frame(online=False), frame(markers=[dict(id=9, px=40)]),
                        frame(markers=[dict(id=5, px=40)] * 65), frame(fps=float('nan'))):
            with self.subTest(payload=str(payload)[:30]):
                self.deliver(frame())
                self.deliver(payload)
                self.assert_unavailable('invalid')

    def test_product_counts_do_not_require_slot_markers(self):
        from vision.n02_publisher import observation

        for ids, counts in [([30, 31, 32, 33], [1, 1, 1, 1]),
                            ([30, 30, 33], [2, 0, 0, 1]), ([], [0, 0, 0, 0])]:
            with self.subTest(ids=ids):
                sample = dict(online=True, age_s=0, fps=23,
                              markers=[dict(id=i, px=60) for i in ids])
                self.deliver(observation(sample, time.time()))
                camera = self.service.vision_snapshot()
                self.assertEqual(camera['state'], 'live')
                self.assertEqual(camera['slots'], ['missing'] * 4)
                self.assertEqual(camera['counts'], counts)

    def test_practice_frame_counts_only_visible_products_without_assigning_slots(self):
        markers = [dict(id=i, px=50) for i in (0, 5, 30, 30, 31, 33, 49)]
        self.deliver(frame(mode='products', markers=markers), retained=True)
        self.assert_unavailable('waiting')
        sample = frame(mode='products', markers=markers)
        self.deliver(sample)
        self.assertEqual(self.service.vision_snapshot(),
                         dict(shelf_id='N02', state='live', mode='products', fps=24,
                              captured_at=sample['captured_at'],
                              slots=['unknown'] * 4, counts=[2, 1, 0, 1]))
        self.deliver(frame(mode='products', markers=[]))
        self.assertEqual(self.service.vision_snapshot()['counts'], [0, 0, 0, 0])
        for payload in (frame(markers=markers), frame(mode='other'),
                        frame(mode='products', markers=[dict(id=50, px=50)])):
            self.deliver(payload)
            self.assert_unavailable('invalid')
        self.deliver(frame())
        self.assertNotIn('mode', self.service.vision_snapshot())
        self.assertEqual(self.service.vision_snapshot()['slots'][0], 'ok')

    def test_expiration_includes_frame_age_at_delivery(self):
        with patch('server.n02_vision.time.time', return_value=100), \
                patch('server.n02_vision.time.monotonic', return_value=10) as clock:
            for timestamp in (96, 102):
                self.deliver(frame(captured_at=timestamp))
                self.assert_unavailable('stale')
            self.deliver(frame(captured_at=98))
            self.assertEqual(self.service.vision_snapshot()['state'], 'live')
            clock.return_value = 11.1
            self.assert_unavailable('stale')

    def test_optional_shelf_markers_are_display_only_and_frame_bound(self):
        with patch.dict(os.environ, {'AGV_N02_SHELVES':'1'}):
            client = FakeClient()
            service = MqttService('localhost', 1883, client=client)
        client.on_connect(client, None, None, reason(), None)
        self.assertEqual(client.subscriptions[0][-1], (TOPIC + '/shelves', 1))
        client.on_subscribe(client, None, 17, [reason() for _ in range(4)], None)
        def emit(topic, value, retain=False):
            client.on_message(client, None, message(topic, value, retain))
        photo = frame(mode='products', markers=[dict(id=30, px=54)])
        shelf = dict(online=True, captured_at=photo['captured_at'], ids=[24, 1, 6, 6])
        emit(TOPIC, photo)
        emit(TOPIC + '/shelves', shelf, True)
        self.assertNotIn('shelf_marker_ids', service.vision_snapshot())
        emit(TOPIC + '/shelves', shelf)
        self.assertEqual(service.vision_snapshot()['shelf_marker_ids'], [1, 6, 6, 24])
        self.assertEqual(service.vision_snapshot()['slots'], ['unknown']*4)
        self.assertEqual(service.vision_snapshot()['counts'], [1, 0, 0, 0])
        emit(TOPIC, dict(photo, captured_at=photo['captured_at']+.01))
        emit(TOPIC + '/shelves', shelf)
        self.assertNotIn('shelf_marker_ids', service.vision_snapshot())
        for ids in ([], [True], [0], [25], [30], [1]*65):
            emit(TOPIC + '/shelves', dict(shelf, captured_at=photo['captured_at']+.01, ids=ids))
            self.assertEqual(service.vision_snapshot().get('shelf_marker_ids'), None if ids else [])
            self.assertEqual(service.vision_snapshot()['counts'], [1, 0, 0, 0])

    def test_disconnect_and_denied_vision_subscription_preserve_fleet_isolation(self):
        self.deliver(frame())
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.deliver(frame())
        self.assert_unavailable('disconnected')
        self.connect(denied=True)
        self.assertTrue(self.service.snapshot()['ready'])
        self.deliver(frame())
        self.assert_unavailable('disconnected')
        self.connect()
        self.assert_unavailable('waiting')

    def socket(self, headers=(), client='127.0.0.1', send_command=False):
        scope = dict(type='websocket', asgi={'version': '3.0'}, scheme='ws',
                     path='/ws/vision/n02', raw_path=b'/ws/vision/n02', query_string=b'',
                     root_path='', client=(client, 1234), server=('127.0.0.1', 8788),
                     headers=[(b'host', b'127.0.0.1:8788'), *headers], subprotocols=[])
        incoming = iter([{'type': 'websocket.connect'},
                         {'type': 'websocket.receive', 'text': '{"type":"order"}'} if send_command
                         else {'type': 'websocket.disconnect', 'code': 1000}])
        events = []

        async def receive():
            return next(incoming)

        async def send(event):
            events.append(event)

        with patch.dict(app.state._state, mqtt_service=self.service, vision_peers=set()):
            asyncio.run(app(scope, receive, send))
            self.assertFalse(app.state.vision_peers)
        return events

    def test_socket_local_read_only_and_credential_checks(self):
        self.deliver(frame())
        self.assertEqual(self.socket(client='192.0.2.1')[0]['type'], 'websocket.close')
        origin = (b'origin', b'http://127.0.0.1')
        unreal = (b'x-agv-vision-client', b'unreal-n02')
        self.assertEqual(self.socket([origin])[0]['type'], 'websocket.close')
        self.assertEqual(self.socket([(b'origin', b'https://example.com'), unreal])[0]['type'],
                         'websocket.close')
        self.assertEqual(self.socket()[0]['type'], 'websocket.accept')
        os.environ['AGV_OBSERVATION_API_TOKEN'] = 'x' * 32
        auth = (b'authorization', b'Bearer ' + b'x' * 32)
        self.assertEqual(self.socket([origin, unreal])[0]['type'], 'websocket.close')
        same_host = (b'origin', b'http://127.0.0.1:8788')
        wrong_port = (b'origin', b'http://127.0.0.1:8789')
        self.assertEqual(self.socket([same_host, unreal, auth])[0]['type'], 'websocket.accept')
        self.assertEqual(self.socket([wrong_port, unreal, auth])[0]['type'], 'websocket.close')
        self.assertEqual(self.socket([same_host, auth])[0]['type'], 'websocket.close')
        self.assertEqual(self.socket([same_host, unreal, auth, (b'forwarded', b'for=127.0.0.1')])[0]['type'],
                         'websocket.close')
        events = self.socket([origin, unreal, auth], send_command=True)
        self.assertEqual(events[0]['type'], 'websocket.accept')
        self.assertEqual(json.loads(events[1]['text']),
                         dict(type='vision.observation', data=self.service.vision_snapshot()))
        self.assertEqual((events[-1]['type'], events[-1]['code']), ('websocket.close', 1008))

    def test_disabled_by_default(self):
        os.environ.pop('AGV_N02_CAMERA')
        self.service = MqttService('localhost', 1883, client=FakeClient())
        self.assertIsNone(self.service.vision_snapshot())
        self.assertEqual(self.socket()[0]['type'], 'websocket.close')
