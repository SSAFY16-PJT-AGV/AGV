"""Field wire integration with an isolated real broker and inert device peers.

The robot peer emits the documented physical telemetry/result schema, but has no
camera, motor, arm, or connection to a real robot. All sockets are loopback and
the test owns both temporary journals and the broker process.
"""
from contextlib import closing, ExitStack
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import paho.mqtt.client as mqtt
from fastapi.testclient import TestClient
from websockets.sync.client import connect

from server.route_occurrence import occurrence_clearance
from server.tests.test_twin_broker_integration import (
    BROKER, connect_publisher, free_port, stop, stop_publisher, wait_for_owned_broker, wait_for_owned_server)
from server.tools.live_pipeline_demo import _get, _start, _write
from server.tools.twin_multi_test import isolated_environment


ROOT = Path(__file__).resolve().parents[2]
ROBOT = 'physical-1'
MAP_ID = 'mat_ssafy_v3@v0'
SESSION = 'loopback-test-session'


def _broker_available():
    extra = os.environ.get('AMQTT_TEST_PATH')
    if extra and importlib.machinery.PathFinder.find_spec('amqtt', [extra]) is not None:
        return True
    return importlib.util.find_spec('amqtt') is not None


def _camera_frame(shelf, capture, occupied):
    first = 4 * (int(shelf[1:]) - 1) + 1
    slots = []
    for slot in range(first, first + 4):
        milk = slot in occupied
        slots.append(dict(slot_id=slot, state='occupied' if milk else 'empty',
                          product_type='milk' if milk else None, marker_id=30 if milk else None))
    return dict(camera_id='camera-test', capture_id=capture, captured_at=time.time(), shelf_id=shelf, slots=slots)


def _robot_slots(shelf, occupied):
    first = 4 * (int(shelf[1:]) - 1) + 1
    rows = []
    for slot in range(first, first + 4):
        milk = slot in occupied
        row = dict(slot=slot - first + 1, slot_id=slot, state='occupied' if milk else 'empty',
                   product_type='milk' if milk else None, item='milk' if milk else 'empty')
        if milk:
            row['marker_id'] = 30
        rows.append(row)
    return dict(shelf=shelf, seen=True, wrong_shelf=None, slots=rows)


def _publish(client, topic, body, *, qos=1, retain=False):
    payload = body if isinstance(body, bytes) else json.dumps(body, allow_nan=False).encode('utf-8')
    info = client.publish(topic, payload, qos=qos, retain=retain)
    if info.rc != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError('test peer publication failed')
    info.wait_for_publish(timeout=3)
    if not info.is_published():
        raise RuntimeError('test peer publication was not acknowledged')


class _DevicePeer:
    """Inert MQTT peer, driven only by test assertions and synthetic evidence."""
    def __init__(self, port, cleanup):
        self.orders = queue.Queue()
        self.connected = threading.Event()
        self.subscribed = threading.Event()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311,
                                  client_id='test-physical-device', reconnect_on_failure=False)
        cleanup.callback(stop_publisher, self.client)

        def on_connect(client, _userdata, _flags, reason, _properties):
            if not reason.is_failure:
                self.connected.set()
                client.subscribe('agv/' + ROBOT + '/order', qos=1)

        def on_subscribe(_client, _userdata, _mid, reasons, _properties):
            if len(reasons) == 1 and reasons[0].value == 1:
                self.subscribed.set()

        def on_message(_client, _userdata, message):
            self.orders.put((message.qos, message.retain, json.loads(message.payload)))

        self.client.on_connect, self.client.on_subscribe = on_connect, on_subscribe
        self.client.on_message = on_message
        self.client.will_set('agv/' + ROBOT + '/conn', b'offline', qos=1, retain=True)
        connect_publisher(self.client, port)
        self.client.loop_start()
        if not self.connected.wait(5) or not self.subscribed.wait(5):
            raise RuntimeError('test device did not receive SUBACK')

    def send(self, kind, body, *, qos=1, retain=False):
        _publish(self.client, 'agv/' + ROBOT + '/' + kind, body, qos=qos, retain=retain)

    def online(self):
        self.send('conn', b'online', retain=True)

    def state(self, node, *, order=None, carrying=None, status='IDLE', edge=None, next_node=None, progress=None):
        state = dict(ts=time.time(), robot_session=SESSION, map_id=MAP_ID,
                     last_node=node, edge=edge, next_node=next_node, progress=progress, dir=None,
                     pose=None, status=status, battery=None, error=None, rejected=None, carrying=carrying,
                     task=None, task_capabilities={'observe': True, 'pick_place': True},
                     order_id=None if order is None else order['order_id'],
                     seq=None if order is None else order['seq'],
                     released_until=None if order is None else order['released_until'])
        self.send('state', state, qos=0, retain=True)

    def finish(self, order, map_data, leg):
        action = order['action_at_end']
        slot = action['slot_id']
        shelf = 'N%02d' % ((slot - 1) // 4 + 1)
        pick = action['type'] == 'pick'
        common = dict(robot_session=SESSION, map_id=MAP_ID, order_id=order['order_id'])
        self.send('event', dict(common, type='rear_clear', event_id='rear-' + leg,
                                seq=1, stopped_at=order['released_until'],
                                cleared_resources=[list(x) for x in occurrence_clearance(map_data, order['nodes'], 0)]))
        source_before = _robot_slots(shelf, {slot} if pick else set())
        after = _robot_slots(shelf, set() if pick else {slot})
        self.send('shelf', dict(common, **source_before, type='shelf_state', event_id='before-' + leg,
                                phase='before', ts=time.time()))
        self.send('shelf', dict(common, **after, type='shelf_state', event_id='after-' + leg,
                                phase='after', ts=time.time()))
        result = dict(common, type='task_result', event_id='result-' + leg, ts=time.time(),
                      shelf=shelf, slot_id=slot, slot=(slot - 1) % 4 + 1, item='milk',
                      action='load' if pick else 'unload', result='done', reason=None,
                      carrying='milk' if pick else None, shelf_state=after)
        self.send('task', result)
        self.send('task', result)  # A replay must not duplicate the stock change or the operation log.
        self.state(order['released_until'], order=order, carrying=result['carrying'])


@unittest.skipUnless(_broker_available(), 'requires aMQTT isolated broker dependency')
class LiveRuntimeMqttTest(unittest.TestCase):
    def wait(self, predicate, label, runtime=None, refresh=None):
        deadline = time.monotonic() + 6
        refresh_at = time.monotonic() + 0.2
        while time.monotonic() < deadline:
            result = predicate()
            if result:
                return result
            if refresh is not None and time.monotonic() >= refresh_at:
                # Real robots report state continuously at 5Hz. Permit loss
                # of an individual QoS0 sample in this real broker test.
                refresh()
                refresh_at = time.monotonic() + 0.2
            time.sleep(.02)
        detail = runtime.snapshot() if runtime is not None else None
        self.fail(f'timed out: {label}; runtime={detail}')

    def test_two_camera_towers_feed_authenticated_twin_without_dispatch(self):
        port = free_port()
        web = free_port()
        while web == port:
            web = free_port()
        base = f'http://127.0.0.1:{web}'
        env = isolated_environment({k: v for k, v in os.environ.items()
                                    if not k.upper().startswith(('AGV_', 'UVICORN_'))})
        site = sysconfig.get_path('purelib')
        with tempfile.TemporaryDirectory(prefix='live-two-towers-') as folder, ExitStack() as cleanup:
            root = Path(folder)
            broker_env = dict(env, PYTHONPATH=os.pathsep.join(filter(None, (os.getenv('AMQTT_TEST_PATH'), site))))
            broker = _start(cleanup, ['-c', BROKER, str(port), str(root / 'broker.ready')],
                            broker_env, root / 'broker.log')
            wait_for_owned_broker(self, broker, root / 'broker.ready')
            example = ROOT / 'server/examples/live_two_towers.json'
            config = json.loads(example.read_text(encoding='utf-8'))
            self.assertEqual((config['robots'], config['dispatch_enabled'], config['auto_observe']), ({}, False, False))
            cameras = config['cameras']
            self.assertEqual(cameras, dict.fromkeys(('N02', 'N03', 'N04', 'N05'), 'tower-storage')
                             | {'N06': 'tower-display'})
            config.update(map_file=str((example.parent / config['map_file']).resolve()),
                          route_database='routes.sqlite3', inventory_database='inventory.sqlite3')
            _write(root / 'live.json', config)
            env.update(PYTHONPATH=os.pathsep.join((str(ROOT), site)), PYTHONUTF8='1',
                       MQTT_HOST='127.0.0.1', MQTT_PORT=str(port), AGV_LIVE_CONFIG=str(root / 'live.json'),
                       AGV_N02_CAMERA='1', AGV_TWIN_UNREAL_TOKEN='T' * 32)
            server = _start(cleanup, ['-m', 'uvicorn', 'server.main:app', '--host', '127.0.0.1',
                                     '--port', str(web), '--no-proxy-headers', '--workers', '1'],
                            env, root / 'server.log')
            wait_for_owned_server(self, server, root / 'server.log', web)
            self.wait(lambda: _get(base + '/live/status')['mqtt']['ready'], 'camera-only SUBACK')
            orders = threading.Event()
            with connect(f'ws://127.0.0.1:{web}/ws/digital-twin', origin=base, proxy=None,
                         additional_headers={'X-AGV-Twin-Token': env['AGV_TWIN_UNREAL_TOKEN']}) as twin:
                for shelf, occupied in (('N02', {5}), ('N06', set())):
                    camera = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cameras[shelf])
                    cleanup.callback(stop_publisher, camera)
                    subscribed = threading.Event()
                    camera.on_connect = lambda c, *_: c.subscribe('agv/+/order', 1)
                    camera.on_subscribe = lambda *_, ready=subscribed: ready.set()
                    camera.on_message = lambda *_: orders.set()
                    connect_publisher(camera, port)
                    camera.loop_start()
                    self.assertTrue(subscribed.wait(3))
                    # Capture IDs are local to each camera, even when both start at one.
                    frame = dict(_camera_frame(shelf, 'frame-1', occupied), camera_id=cameras[shelf])
                    _publish(camera, 'vision/shelf/' + shelf, frame)
                stamp = time.time()
                _publish(camera, 'vision/markers/N02', dict(shelf_id='N02', mode='products', online=True,
                         captured_at=stamp, fps=15, markers=[dict(id=32, px=60)]))
                self.wait(lambda: _get(base + '/live/status')['inventory']['practice'], 'practice persisted')
                frames = [json.loads(twin.recv(timeout=4)) for _ in range(8)]
                self.assertTrue(all(msg['type'] == 'shelf.inventory' for msg in frames))
                slots = {(msg['data']['shelf_id'], msg['data']['slot_index']): msg['data'] for msg in frames}
                self.assertEqual(set(slots), {(s, i) for s in ('SHELF_MILK', 'SHELF_CUSTOMER') for i in range(4)})
                self.assertEqual(slots['SHELF_MILK', 0]['product_type'], 'Milk')
                self.assertFalse(slots['SHELF_CUSTOMER', 0]['occupied'])
                live = _get(base + '/live/status')
                self.assertFalse(live['dispatch_enabled'])
                self.assertEqual(live['routes'], [])
                stock = live['inventory']
                self.assertEqual(stock['practice'], dict(captured_at=stamp, counts=[0, 0, 1, 0]))
                self.assertIsNone(stock['plan'])
                self.assertEqual(_get(base + '/control/status')['live']['inventory'], stock)
                self.assertEqual((stock['jobs'], stock['claims']), ([], []))
                self.assertEqual([(s['slot_id'], s['observer'], s['state']) for s in stock['slots']
                                  if s['slot_id'] in (5, 21)], [(5, 'camera:tower-storage', 'occupied'),
                                                               (21, 'camera:tower-display', 'empty')])
                with closing(sqlite3.connect(root / 'inventory.sqlite3')) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM live_practice_samples').fetchone()[0], 1)
                    rows = db.execute('SELECT observer, shelf_id FROM live_inventory_frames ORDER BY shelf_id')
                    self.assertEqual(rows.fetchall(), [('camera:tower-storage', 'N02'), ('camera:tower-display', 'N06')])
                self.assertFalse(orders.wait(.3), 'camera-only mode published a robot order')

    def test_camera_shipment_drives_two_corroborated_physical_wire_legs(self):
        # A dedicated broker and fresh DBs avoid all operational endpoints.
        port = free_port()
        env = isolated_environment(os.environ)
        extra = os.environ.get('AMQTT_TEST_PATH')
        # Windows venv launchers can fork the underlying interpreter, whose
        # PID would differ from the launcher PID recorded by Popen. Own the
        # broker's real PID directly, while exposing the venv's dependencies.
        env['PYTHONPATH'] = os.pathsep.join(p for p in (extra, sysconfig.get_path('purelib')) if p)
        with tempfile.TemporaryDirectory(prefix='live-runtime-mqtt-') as folder, ExitStack() as cleanup, \
                patch.dict(os.environ, {**env, 'MQTT_HOST': '127.0.0.1', 'MQTT_PORT': str(port)}, clear=True):
            path = Path(folder)
            ready_file = path / 'broker.ready'
            log = cleanup.enter_context((path / 'broker.log').open('w', encoding='utf-8'))
            broker = subprocess.Popen([getattr(sys, '_base_executable', sys.executable), '-c', BROKER,
                                       str(port), str(ready_file)],
                                      env=env, stdout=log, stderr=log,
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            cleanup.callback(stop, broker)
            wait_for_owned_broker(self, broker, ready_file)
            map_data = json.loads((ROOT / 'maps/mat_ssafy_v3.json').read_text(encoding='utf-8'))
            config = path / 'physical.json'
            config.write_text(json.dumps(dict(map_file=str(ROOT / 'maps/mat_ssafy_v3.json'),
                route_database='routes.sqlite3', inventory_database='inventory.sqlite3',
                robots={ROBOT: {'start_node': 'D07', 'incoming_edge': 'E_D07', 'twin_id': 'AGV_01'}},
                cameras={'N02': 'camera-test', 'N06': 'camera-test'}, dispatch_enabled=True,
                auto_observe=False, inventory_max_age=30, state_max_age=10)), encoding='utf-8')
            os.environ['AGV_LIVE_CONFIG'] = str(config)
            os.environ['AGV_N02_CAMERA'] = '1'
            from server.main import app
            http = cleanup.enter_context(TestClient(app, client=('127.0.0.1', 32001), base_url='http://127.0.0.1'))
            runtime = app.state.live_runtime
            self.wait(lambda: runtime.mqtt.ready, 'server MQTT SUBACK', runtime)
            peer = _DevicePeer(port, cleanup)
            camera = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311,
                                 client_id='test-camera', reconnect_on_failure=False)
            cleanup.callback(stop_publisher, camera)
            camera_ready = threading.Event()
            camera.on_connect = lambda _c, _u, _f, reason, _p: camera_ready.set() if not reason.is_failure else None
            connect_publisher(camera, port)
            camera.loop_start()
            self.assertTrue(camera_ready.wait(5))

            products = ('milk', 'tissue', 'egg', 'juice')
            plan = dict(revision=0, initial={p: [5 if p == 'milk' else 0, 0, 0, 0] for p in products},
                        targets={p: 0 for p in products}, customer={p: p == 'milk' for p in products})
            saved = http.put('/live/plan', json=plan, headers={'Origin': 'http://127.0.0.1'})
            self.assertEqual(saved.status_code, 200)
            peer.online()
            peer.state('D07')
            self.wait(lambda: runtime.routes.idle().get(ROBOT), 'verified initial parking', runtime)
            _publish(camera, 'vision/shelf/N02', _camera_frame('N02', 'capture-n02', {5}))
            _publish(camera, 'vision/shelf/N06', _camera_frame('N06', 'capture-n06', set()))

            qos, retained, first = self.wait(lambda: peer.orders.get_nowait() if not peer.orders.empty() else None,
                                             'physical pickup order from camera shortage', runtime)
            self.assertEqual((qos, retained), (1, False))
            self.assertEqual(first['nodes'], ['D07', 'N07', 'N02', 'D02'])
            self.assertEqual(first['action_at_end'], {'type': 'pick', 'slot_id': 5, 'product_type': 'milk'})
            self.wait(lambda: runtime.routes.leg(first['order_id'])['state'] == 'published', 'pickup PUBACK', runtime)
            self.assertTrue(runtime.routes.list_occupancy())
            peer.state('D07', order=first, status='MOVING', edge=['D07', 'N07'], next_node='N07', progress=.1)
            peer.finish(first, map_data, 'pick')

            qos, retained, second = self.wait(lambda: peer.orders.get_nowait() if not peer.orders.empty() else None,
                                              'physical delivery order after verified pickup', runtime,
                                              refresh=lambda: peer.state(first['released_until'], order=first, carrying='milk'))
            self.assertEqual((qos, retained), (1, False))
            self.assertEqual(second['nodes'], ['D02', 'N02', 'N03', 'J07', 'J06', 'N06', 'D06'])
            self.assertEqual(second['action_at_end'], {'type': 'place', 'slot_id': 21, 'product_type': 'milk'})
            self.assertNotEqual(first['order_id'], second['order_id'])
            self.wait(lambda: runtime.routes.leg(second['order_id'])['state'] == 'published', 'delivery PUBACK', runtime)
            peer.finish(second, map_data, 'place')

            self.wait(lambda: runtime.routes.leg(second['order_id'])['state'] == 'finished',
                      'correlated physical task completion', runtime,
                      refresh=lambda: peer.state(second['released_until'], order=second))
            stock = runtime.inventory.snapshot()
            jobs = stock['jobs']
            self.assertEqual(len(jobs), 1)
            self.assertEqual((jobs[0]['state'], jobs[0]['source_slot_id'], jobs[0]['destination_slot_id']),
                             ('completed', 5, 21))
            slots = {row['slot_id']: row for row in stock['slots']}
            self.assertEqual((slots[5]['state'], slots[21]['state'], slots[21]['product_type']),
                             ('empty', 'occupied', 'milk'))
            self.assertEqual(stock['claims'], [])
            self.assertEqual(runtime.routes.list_occupancy(), {})
            self.assertEqual(runtime.routes.idle()[ROBOT]['node'], 'D06')
            response = http.get('/live/status')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['inventory']['jobs'][0]['state'], 'completed')
            balance = response.json()['inventory']['plan']
            self.assertEqual(balance['initial']['milk'], [5, 0, 0, 0])
            self.assertEqual(balance['on_hand']['milk'], [4, 0, 0, 0])
            self.assertEqual(balance['revision'], 2)
            logs = http.get('/logs').json()['logs']
            self.assertEqual([row['event_type'] for row in logs],
                             ['DEPARTURE', 'ARRIVAL', 'PICK_SUCCESS', 'DEPARTURE', 'ARRIVAL', 'PLACE_SUCCESS'])
            self.assertEqual([row['current_node'] for row in logs], ['D07', 'D02', 'D02', 'D02', 'D06', 'D06'])
            self.assertEqual([logs[i]['shelf_id'] for i in (2, 5)], ['SHELF_MILK', 'SHELF_CUSTOMER'])
            run = logs[0]['run_id']
            self.assertTrue(all((row['agv_id'], row['product_type'], row['source'], row['run_id']) ==
                                ('AGV_01', 'Milk', 'live', run) and row['timestamp'].endswith('+00:00')
                                for row in logs))
            page = http.get('/logs?limit=2').json()
            self.assertEqual(page, dict(logs=logs[:2], next_after_id=logs[1]['id'], has_more=True))
            params = dict(after_id=page['next_after_id'], agv_id='AGV_01', event_type='PICK_SUCCESS', run_id=run)
            self.assertEqual(http.get('/logs', params=params).json()['logs'], [logs[2]])
            for key in ('run_id', 'agv_id', 'event_type'):
                self.assertFalse(http.get('/logs', params={key: 'absent'}).json()['logs'])
            with closing(sqlite3.connect((path / 'routes.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                self.assertEqual([dict(r) for r in db.execute('SELECT * FROM operation_logs ORDER BY id')], logs)
                for leg in (first, second):
                    key = leg['order_id']
                    self.assertEqual(db.execute('SELECT state FROM live_legs WHERE order_id=?', (key,)).fetchone()[0],
                                     'finished')
                    self.assertEqual({r['event_id'] for r in logs if r['event_id'].startswith(key + ':')},
                                     {key + suffix for suffix in (':departure', ':arrival', ':result')})
            with http.websocket_connect('ws://127.0.0.1/ws/vision/n02') as diagnostic:
                self.assertEqual(diagnostic.receive_json()['type'], 'vision.observation')
                control = http.get('/control/status').json()
                self.assertTrue(control['live_twin_enabled'])
                self.assertFalse(control['enabled'])
                self.assertEqual((control['peers'], control['vision_peers']), (0, 1))
                with http.websocket_connect('ws://127.0.0.1/ws/digital-twin') as socket:
                    self.assertEqual(socket.receive_json()['type'], 'shelf.inventory')
                    control = http.get('/control/status').json()
                    self.assertTrue(control['live']['mqtt']['ready'])
                    self.assertEqual((control['peers'], control['vision_peers']), (1, 1))

            _revision, messages = runtime.twin.events_since(0)
            actions = [(i, msg['data']) for i, msg in enumerate(messages) if msg['type'] == 'robot.action']
            self.assertEqual([(d['action'], d['shelf_id'], d['slot_index'], d['product_type']) for _, d in actions],
                             [('grab', 'SHELF_MILK', 0, 'Milk'), ('place', 'SHELF_CUSTOMER', 0, 'Milk')])
            for (index, action), occupied in zip(actions, (False, True)):
                self.assertTrue(any(msg['type'] == 'shelf.inventory' and msg['data']['shelf_id'] == action['shelf_id']
                                    and msg['data']['slot_index'] == action['slot_index'] and
                                    msg['data']['occupied'] is occupied for msg in messages[index + 1:]))


if __name__ == '__main__':
    unittest.main()
