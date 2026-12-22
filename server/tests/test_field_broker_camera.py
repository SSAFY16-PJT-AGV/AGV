"""Real Mosquitto/TLS, direct control and PC camera entry points with inert images."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

try:
    import cv2
except ImportError:
    cv2 = None
from dotenv import dotenv_values
from websockets.sync.client import connect

from agv.link import MqttLink
from server.tools.field_broker import field_permissions, prepare
from server.tools.twin_multi_test import HTTP, ROOT, isolated_environment, stop_process
from vision import n02_camera
from server.tests.shelf_fixture import ShelfCameraFixture


MOSQUITTO = os.getenv('MOSQUITTO_EXE')
OPENSSL = os.getenv('OPENSSL_EXE') or shutil.which('openssl')
ROBOT = 'physical-test-camera'
CAMERA = 'pc-c270-test'


def _port(host):
    with socket.socket() as listener:
        listener.bind((host, 0))
        return listener.getsockname()[1]


class FieldPermissionsTest(unittest.TestCase):
    def test_camera_roles_can_report_only_assigned_shelves(self):
        roles, robots, cameras = field_permissions({'robots': {'physical-1': {}, 'physical-2': {}},
                                                    'cameras': {'N01': 'first', 'N02': 'second', 'N03': 'first'}})
        self.assertEqual(roles[cameras['first']['role']], ['write vision/shelf/N01', 'write vision/shelf/N03'])
        self.assertEqual(roles[cameras['second']['role']], ['write vision/shelf/N02', 'write vision/markers/N02'])
        self.assertIn('read agv/physical-1/order', roles[robots['physical-1']])
        self.assertNotIn('read agv/physical-2/order', roles[robots['physical-1']])
        self.assertIn('write agv/physical-2/order', roles['controller'])


@unittest.skipUnless(MOSQUITTO and OPENSSL and cv2 is not None, 'requires Mosquitto, OpenSSL and OpenCV')
class FieldCameraNetworkTest(unittest.TestCase):
    def test_production_camera_entrypoint_updates_real_direct_server(self):
        host = os.getenv('AGV_FIELD_TEST_HOST', '127.0.0.1')
        port, web_port = _port(host), _port('127.0.0.1')
        base = f'http://127.0.0.1:{web_port}'
        with ExitStack() as cleanup:
            root = Path(cleanup.enter_context(tempfile.TemporaryDirectory(
                prefix='agv-field-camera-', dir=os.getenv('AGV_MQTT_ASCII_TEMP'))))
            cfg = root / 'live.json'
            cfg.write_text(json.dumps({'map_file': str(ROOT / 'maps/mat_ssafy_v3.json'),
                                       'route_database': 'routes.sqlite3', 'inventory_database': 'inventory.sqlite3',
                                       'robots': {ROBOT: {'start_node': 'N01', 'incoming_edge': 'E12', 'twin_id': 'AGV_01'}},
                                       'cameras': {'N02': CAMERA}, 'dispatch_enabled': False}), encoding='utf-8')
            broker_dir = root / 'broker'
            broker_config, manifest = prepare(broker_dir, executable=MOSQUITTO, openssl=OPENSSL,
                                               host=host, port=port, live_config=cfg, days=1)
            log = cleanup.enter_context((root / 'process.log').open('w', encoding='utf-8'))
            broker = subprocess.Popen([MOSQUITTO, '-c', str(broker_config)], stdout=log, stderr=log,
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            cleanup.callback(stop_process, broker)
            cert = str(broker_dir / manifest['certificate'])
            context = ssl.create_default_context(cafile=cert)
            deadline = time.monotonic() + 15
            while True:
                try:
                    with socket.create_connection((host, port), timeout=.5) as sock:
                        with context.wrap_socket(sock, server_hostname=host):
                            break
                except OSError:
                    if time.monotonic() >= deadline or broker.poll() is not None:
                        self.fail('test TLS broker not ready')
                    time.sleep(.1)
            # Exercise the real startup order where the Jetson is already
            # connected and its retained conn/state exist before the server.
            device = dotenv_values(broker_dir / manifest['robots'][ROBOT])
            robot = MqttLink(ROBOT, host, port, username=device['MQTT_USERNAME'], password=device['MQTT_PASSWORD'], tls_ca=cert)
            cleanup.callback(robot.stop)
            robot.start()
            self.assertTrue(robot.wait_connected(5))

            def publish_robot():
                robot.publish_state({'ts': time.time(), 'robot_session': 'field-camera-test', 'map_id': 'mat_ssafy_v3@v0',
                                     'last_node': 'N01', 'edge': None, 'next_node': None, 'progress': None, 'dir': None,
                                     'pose': None, 'status': 'IDLE', 'battery': .8, 'error': None, 'rejected': None,
                                     'carrying': None, 'task': None, 'task_capabilities': {'observe': True, 'pick_place': False},
                                     'order_id': None, 'seq': None, 'released_until': None})

            publish_robot()
            time.sleep(.2)
            env = isolated_environment({k: v for k, v in os.environ.items() if not k.upper().startswith('AGV_')})
            env.update(PYTHONPATH=os.pathsep.join((str(ROOT), sysconfig.get_paths()['purelib'])), PYTHONUTF8='1')
            server = subprocess.Popen([getattr(sys, '_base_executable', sys.executable), '-m', 'server.tools.direct_control',
                                       '--settings', str(broker_dir / manifest['controller']), '--web-port', str(web_port)],
                                      cwd=ROOT, env=env, stdout=log, stderr=log,
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            cleanup.callback(stop_process, server)

            def get(path):
                with HTTP.open(base + path, timeout=1) as response:
                    return json.load(response)

            def wait(predicate, refresh=None):
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    if refresh:
                        refresh()
                    try:
                        value = predicate()
                        if value:
                            return value
                    except OSError:
                        pass
                    if server.poll() is not None:
                        self.fail('direct control server exited')
                    time.sleep(.1)
                self.fail('timed out waiting for camera or robot state')

            wait(lambda: get('/live/status')['mqtt']['ready'])
            self.assertIsNone(get('/live/status')['robots'][ROBOT])

            fixture = ShelfCameraFixture('N02', CAMERA, scenario='warehouse-milk')
            cfg_camera = root / 'camera.json'
            self.assertTrue(cv2.imwrite(str(root / 'empty.png'), fixture.reference))
            cfg_camera.write_text(json.dumps({**fixture.config, 'empty_reference': 'empty.png'}), encoding='utf-8')
            stopped, released = threading.Event(), threading.Event()
            failures = []

            class Camera:
                def isOpened(self):
                    return True

                def set(self, *_args):
                    return True

                def grab(self):
                    time.sleep(.025)
                    return not stopped.is_set()

                def retrieve(self):
                    return True, fixture.image

                def release(self):
                    released.set()

            def camera_run():
                try:
                    with patch.object(cv2, 'VideoCapture', return_value=Camera()), \
                            patch.object(n02_camera.tempfile, 'gettempdir', return_value=str(root)):
                        n02_camera.main(['--start', '--camera-index', '1', '--inventory-config', str(cfg_camera),
                                         '--mqtt-settings', str(broker_dir / manifest['cameras'][CAMERA]['settings'])])
                except (RuntimeError, OSError) as error:
                    if not stopped.is_set():
                        failures.append(str(error))

            camera = threading.Thread(target=camera_run, daemon=True)
            camera.start()
            cleanup.callback(camera.join, 5)
            cleanup.callback(stopped.set)

            def stock():
                result = get('/live/status')
                slots = {row['slot_id']: row for row in result['inventory']['slots']}
                return result if slots[5]['state'] == 'empty' and result['robots'].get(ROBOT) else None

            status = wait(stock, refresh=publish_robot)
            self.assertFalse(status['dispatch_enabled'])
            self.assertEqual(status['inventory']['jobs'], [])
            self.assertEqual(get('/control/status')['vision']['slots'], ['ok'] * 4)
            camera_settings = dotenv_values(broker_dir / manifest['cameras'][CAMERA]['settings'])
            unauthorized = n02_camera.make_sender(port, host=host, topic='agv/' + ROBOT + '/order',
                                                   username=camera_settings['MQTT_USERNAME'],
                                                   password=camera_settings['MQTT_PASSWORD'], tls_ca=cert)
            try:
                unauthorized(b'{"test":"camera-does-not-control-motion"}')
            except (OSError, RuntimeError, subprocess.SubprocessError):
                pass  # MQTT 3.1.1 may acknowledge a denied publication or disconnect it.
            time.sleep(.25)
            self.assertEqual(robot.poll(), [])
            local_token = dotenv_values(broker_dir / manifest['controller'])['AGV_TWIN_UNREAL_TOKEN']
            with connect(f'ws://127.0.0.1:{web_port}/ws/digital-twin', proxy=None,
                         origin=f'http://127.0.0.1:{web_port}',
                         additional_headers={'X-AGV-Twin-Token': local_token}) as ws:
                observed = set()
                for _ in range(30):
                    message = json.loads(ws.recv(timeout=3))
                    observed.add(message['type'])
                    if {'robot.state', 'shelf.inventory'} <= observed:
                        break
                self.assertTrue({'robot.state', 'shelf.inventory'} <= observed)
            self.assertEqual(robot.poll(), [])
            stopped.set()
            camera.join(5)
            self.assertTrue(released.is_set())
            self.assertEqual(failures, [])
            wait(lambda: next(row for row in get('/live/status')['inventory']['slots']
                              if row['slot_id'] == 5)['state'] == 'unknown')
