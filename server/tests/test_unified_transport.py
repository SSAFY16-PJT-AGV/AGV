"""Opt-in wire test with disposable loopback brokers, inert peers and one HTTP server.

Set AGV_TRANSIT_MOSQUITTO to an installed Mosquitto executable and run
python -m unittest server.tests.test_unified_transport with PowerShell 7 on PATH.
The test creates its own TLS identities and journals. No device is contacted.
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request

import paho.mqtt.client as mqtt
from websockets.sync.client import connect

from server.tests.test_twin_broker_integration import (
    LOCAL_HTTP, connect_publisher, free_port, stop_publisher, wait_for_owned_server)
from server.tools.live_pipeline_demo import ROOT, _get, _start, _wait
from server.tools.twin_multi_test import isolated_environment, stop_process


TOPIC = 'agv/physical-1/'
HOST = '127.0.0.1'
BROKER = os.getenv('AGV_TRANSIT_MOSQUITTO')


def _publish(client, topic, data):
    info = client.publish(topic, data if isinstance(data, bytes) else json.dumps(data), qos=1)
    info.wait_for_publish(timeout=3)
    if not info.is_published():
        raise RuntimeError('loopback publish not acknowledged: ' + topic)


def _command(base, key, command):
    req = Request(base + '/command', json.dumps(dict(command=command)).encode(),
                  headers={'Content-Type': 'application/json', 'X-Transit-Key': key})
    with LOCAL_HTTP.open(req, timeout=3) as response:
        return json.load(response)


def _peer(stack, port, topics, tls=None):
    inbox = queue.Queue()
    ready = threading.Event()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
    if tls:
        client.tls_set(*(str(tls / name) for name in ('ca.crt', 'receiver.crt', 'receiver.key')))
    client.on_connect = lambda c, *_: c.subscribe([(t, 1) for t in topics])
    client.on_message = lambda c, u, msg: inbox.put((msg.topic, msg.retain, msg.payload))

    def on_subscribe(c, u, mid, reasons, props):
        if [r.value for r in reasons] == [1] * len(topics):
            ready.set()

    client.on_subscribe = on_subscribe
    connect_publisher(client, port)
    stack.callback(stop_publisher, client)
    client.loop_start()
    if not ready.wait(4):
        raise RuntimeError('loopback subscriptions unavailable')
    return client, inbox


@unittest.skipUnless(BROKER and shutil.which('pwsh'), 'requires AGV_TRANSIT_MOSQUITTO and pwsh')
class UnifiedTransportTest(unittest.TestCase):
    def test_tower_observation_and_single_scoped_agv_order_on_one_app(self):
        ports = set()
        while len(ports) < 3:
            ports.add(free_port())
        web, tower, vehicle = ports
        base = f'http://{HOST}:{web}'
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            folder = root / 'trip'
            env = isolated_environment({k: v for k, v in os.environ.items()
                                        if not k.upper().startswith(('AGV_', 'UVICORN_'))})
            subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-File',
                            str(ROOT / 'server/New-TransitSession.ps1'), '-OutputDir', str(folder),
                            '-TeamServe', '-BrokerIP', HOST, '-Port', str(vehicle), '-EditorPort', str(web)],
                           env=env, check=True, timeout=25, stdout=subprocess.DEVNULL)
            config = root / 'tower.conf'
            config.write_text(f'listener {tower} {HOST}\nallow_anonymous true\nlog_type all\nlog_dest stderr\n',
                              encoding='ascii')
            log = root / 'tower.log'
            broker = subprocess.Popen([BROKER, '-c', str(config)], env=env, cwd=root,
                                      stdout=stack.enter_context(log.open('wb')), stderr=subprocess.STDOUT,
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            stack.callback(stop_process, broker)
            _wait(lambda: b' running' in log.read_bytes(), {'tower': broker}, 5, 'owned tower broker')
            camera, leaks = _peer(stack, tower, ['agv/+/order', 'agv/+/hold'])
            spec = json.loads((ROOT / 'server/examples/live_two_towers.json').read_bytes())
            spec.update(map_file=str(ROOT / 'maps/mat_ssafy_v3.json'),
                        route_database='routes.sqlite3', inventory_database='stock.sqlite3')
            (root / 'live.json').write_text(json.dumps(spec), encoding='utf8')
            env.update(PYTHONPATH=os.pathsep.join(sys.path), PYTHONDONTWRITEBYTECODE='1',
                       PYTHONUTF8='1', MQTT_HOST=HOST, MQTT_PORT=str(tower), AGV_FIELD_SESSION='1',
                       AGV_LIVE_CONFIG=str(root / 'live.json'), AGV_JETSON_01='physical-1',
                       AGV_N02_CAMERA='1', AGV_MAP_TRACKING='1', AGV_PASSIVE_PATCH='1', AGV_RISK_PHYSICAL='1',
                       AGV_TRANSIT_FOLDER=str(folder), AGV_TRANSIT_MOSQUITTO=BROKER,
                       AGV_TWIN_UNREAL_TOKEN=secrets.token_hex(32))
            app = _start(stack, ['-B', '-m', 'uvicorn', 'server.main:app', '--host', HOST, '--port',
                                 str(web), '--no-proxy-headers', '--workers', '1'], env, root / 'app.log')
            try:
                wait_for_owned_server(self, app, root / 'app.log', web)
            except AssertionError:
                self.fail((root / 'app.log').read_text(encoding='utf8', errors='replace')[-1600:])
            procs = {'tower': broker, 'app': app}
            _wait(lambda: _get(base + '/live/status')['mqtt']['ready'], procs, 6, 'tower subscription')
            try:
                _get(base + '/status')
            except HTTPError as exc:
                self.fail(f'one-click does not expose the vehicle station on the same port: HTTP {exc.code}')
            _wait(lambda: _get(base + '/status')['broker'], procs, 5, 'private mTLS subscription')
            robot, orders = _peer(stack, vehicle, [TOPIC + 'order', TOPIC + 'hold'], folder)
            key = (folder / 'local.key').read_text(encoding='ascii').strip()
            twin = stack.enter_context(connect(f'ws://{HOST}:{web}/ws/digital-twin', proxy=None,
                                               origin=base, close_timeout=1, additional_headers={
                                                   'X-AGV-Twin-Token': env['AGV_TWIN_UNREAL_TOKEN']}))
            slots = [dict(slot_id=i, state='empty', product_type=None, marker_id=None) for i in range(5, 9)]
            slots[0].update(state='occupied', product_type='milk', marker_id=30)
            _publish(camera, 'vision/shelf/N02', dict(camera_id='tower-storage', shelf_id='N02',
                     capture_id='wire-1', slots=slots, captured_at=time.time()))
            _publish(robot, TOPIC + 'conn', b'online')
            idle = dict(robot_session='abc0123456789def', map_id='mat_ssafy_v3@v0', order_id=None,
                        seq=None, released_until=None, status='IDLE', last_node='D07', obs_id=0,
                        hold_ready=True, edge=None, next_node=None, error=None, rejected=None,
                        task=None, carrying=None, pose=dict(x=0., y=508., th=0., src='start'))

            def ready():
                _publish(robot, TOPIC + 'state', dict(idle, ts=time.time()))
                status = _get(base + '/status')
                return (status['phase'] == 'READY' and status['editor'] and
                        status['robot']['link'] == 'ONLINE' and status['robot']['age'] < .2)

            _wait(ready, procs, 6, 'station supervision and idle peer')
            seen = set()
            deadline = time.monotonic() + 4
            while len(seen) < 2 and time.monotonic() < deadline:
                message = json.loads(twin.recv(timeout=4))
                data = message['data']
                if message['type'] == 'shelf.inventory' and data['shelf_id'] == 'SHELF_MILK' and data['slot_index'] == 0:
                    self.assertEqual(data['product_type'], 'Milk')
                    seen.add('tower')
                if message['type'] == 'robot.state' and data['agv_id'] == 'AGV_01' and data['position_valid']:
                    self.assertEqual(data['current_node'], 'D07')
                    seen.add('vehicle')
            self.assertEqual(seen, {'tower', 'vehicle'})
            dashboard = _get(base + '/control/status')
            self.assertFalse(dashboard['live']['dispatch_enabled'])
            self.assertEqual([r['state']['last_node'] for r in dashboard['robots']], ['D07'])
            self.assertTrue(any(s['slot_id'] == 5 and s['state'] == 'occupied'
                                for s in dashboard['live']['inventory']['slots']))
            self.assertTrue(orders.empty(), 'an observation caused unsolicited motion')
            with self.assertRaises(HTTPError) as denied:
                _command(base, 'invalid', '이동 N01')
            self.assertEqual(denied.exception.code, 403)
            _wait(ready, procs, 4, 'fresh report')
            order = _command(base, key, '이동 N01')
            self.assertEqual(order['nodes'], ['D07', 'N07', 'N01'])
            self.assertEqual(order['action_at_end'], {'type': 'none'})
            topic, retained, payload = orders.get(timeout=3)
            self.assertEqual((topic, retained, json.loads(payload)), (TOPIC + 'order', False, order))
            with self.assertRaises(HTTPError) as duplicate:
                _command(base, key, '이동 N01')
            self.assertEqual(duplicate.exception.code, 409)
            self.assertEqual(_command(base, key, '정지')['phase'], 'HOLDING')
            topic, retained, payload = orders.get(timeout=3)
            self.assertEqual((topic, retained), (TOPIC + 'hold', False))
            self.assertEqual(json.loads(payload), dict(map_id=idle['map_id'], order_id=order['order_id'],
                                                       seq=1, robot_session=idle['robot_session']))
            # Holding the vehicle must not stop the inventory side of the same application.
            _publish(camera, 'vision/shelf/N06', dict(camera_id='tower-display', shelf_id='N06',
                     capture_id='wire-1', captured_at=time.time(),
                     slots=[dict(slot_id=i, state='empty', product_type=None, marker_id=None) for i in range(21, 25)]))

            def received_both():
                stock = _get(base + '/live/status')['inventory']['slots']
                return {(s['slot_id'], s['observer'], s['state']) for s in stock if s['slot_id'] in (5, 21)} == {
                    (5, 'camera:tower-storage', 'occupied'), (21, 'camera:tower-display', 'empty')}

            _wait(received_both, procs, 5, 'both camera tower reports across vehicle stop')
            self.assertTrue(_get(base + '/status')['broker'])
            self.assertTrue(leaks.empty(), 'vehicle command leaked to tower broker')
            self.assertTrue(orders.empty(), 'duplicate vehicle command')
