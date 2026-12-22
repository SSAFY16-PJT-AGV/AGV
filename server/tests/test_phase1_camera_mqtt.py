"""Camera-only N02 production publisher → TLS Mosquitto → server.main → Unreal socket."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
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
import paho.mqtt.client as mqtt

from server.tools.field_broker import prepare
from server.tools.live_pipeline_demo import _get, _port, _start, _wait, _write
from server.tools.phase1_shelf_probe import Phase1ShelfProbe, run_probe
from server.tools.twin_multi_test import ROOT, isolated_environment, stop_process
from vision import n02_camera
from vision.live_demo_camera import ShelfCameraFixture


MOSQUITTO = os.getenv('MOSQUITTO_EXE')
OPENSSL = os.getenv('OPENSSL_EXE') or shutil.which('openssl')
CAMERA = 'phase1-camera-test'


@unittest.skipUnless(MOSQUITTO and OPENSSL and cv2 is not None, 'requires Mosquitto, OpenSSL and OpenCV')
class Phase1CameraMqttTest(unittest.TestCase):
    def assert_order_denied(self, settings, host, port, cert):
        credentials = dotenv_values(settings)
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5,
                             reconnect_on_failure=False)
        client.username_pw_set(credentials['MQTT_USERNAME'], credentials['MQTT_PASSWORD'])
        client.tls_set(ca_certs=str(cert))
        connected, acknowledged = threading.Event(), threading.Event()
        reasons = []
        client.on_connect = lambda _c, _u, _f, reason, _p: connected.set() if not reason.is_failure else None

        def published(_client, _userdata, _mid, reason, _properties):
            reasons.append(reason)
            acknowledged.set()

        client.on_publish = published
        try:
            client.connect(host, port)
            client.loop_start()
            self.assertTrue(connected.wait(3))
            client.publish('agv/phase1-acl-test/order', b'{"isolated_test":true}', qos=1)
            self.assertTrue(acknowledged.wait(3))
            self.assertTrue(reasons[0].is_failure, 'camera-only role must have no order publication right')
        finally:
            client.disconnect()
            client.loop_stop()

    def test_production_capture_confirms_empty_occupied_empty_without_robot(self):
        host = os.getenv('AGV_FIELD_TEST_HOST', '127.0.0.1')
        broker_port, web_port = _port(host), _port()
        base = f'http://127.0.0.1:{web_port}'
        with ExitStack() as cleanup:
            root = Path(cleanup.enter_context(tempfile.TemporaryDirectory(
                prefix='agv-phase1-camera-', dir=os.getenv('AGV_MQTT_ASCII_TEMP'))))
            config = root / 'live.json'
            _write(config, {'map_file': str(ROOT / 'maps/mat_ssafy_v3.json'),
                            'route_database': 'routes.sqlite3', 'inventory_database': 'inventory.sqlite3',
                            'robots': {}, 'cameras': {'N02': CAMERA},
                            'dispatch_enabled': False, 'auto_observe': False, 'inventory_max_age': 5})
            broker_dir = root / 'broker'
            broker_config, manifest = prepare(broker_dir, executable=MOSQUITTO, openssl=OPENSSL,
                                               host=host, port=broker_port, live_config=config, days=1)
            self.assertEqual(manifest['robots'], {})
            self.assertNotIn('/order', (broker_dir / 'acl.txt').read_text(encoding='ascii'))
            log = cleanup.enter_context((root / 'broker-process.log').open('w', encoding='utf-8'))
            broker = subprocess.Popen([MOSQUITTO, '-c', str(broker_config)], stdout=log, stderr=log,
                                      creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            cleanup.callback(stop_process, broker)
            context = ssl.create_default_context(cafile=str(broker_dir / manifest['certificate']))
            deadline = time.monotonic() + 15
            while True:
                try:
                    with socket.create_connection((host, broker_port), timeout=.5) as connection:
                        with context.wrap_socket(connection, server_hostname=host):
                            break
                except OSError:
                    if broker.poll() is not None or time.monotonic() >= deadline:
                        self.fail('isolated TLS broker not ready')
                    time.sleep(.1)

            controller_settings = broker_dir / manifest['controller']
            camera_settings = broker_dir / manifest['cameras'][CAMERA]['settings']
            for settings in (controller_settings, camera_settings):
                self.assert_order_denied(settings, host, broker_port, broker_dir / manifest['certificate'])

            env = isolated_environment({key: value for key, value in os.environ.items()
                                        if not key.upper().startswith('AGV_')})
            env.update(PYTHONPATH=os.pathsep.join((str(ROOT), sysconfig.get_paths()['purelib'])),
                       PYTHONUTF8='1')
            server = _start(cleanup, ['-m', 'server.tools.direct_control', '--settings', str(controller_settings),
                                      '--web-port', str(web_port)], env, root / 'server.log')
            services = {'broker': broker, 'server': server}
            _wait(lambda: _get(base + '/live/status')['mqtt']['ready'], services, 30, 'camera-only runtime')

            fixture = ShelfCameraFixture('N02', CAMERA, scenario='customer-milk')
            empty, occupied = fixture.reference.copy(), fixture.image.copy()
            fixture.image = empty
            camera_config = root / 'camera.json'
            self.assertTrue(cv2.imwrite(str(root / 'empty.png'), empty))
            _write(camera_config, {**fixture.config, 'empty_reference': 'empty.png'})
            stopped, released = threading.Event(), threading.Event()
            failures = []

            class InertCamera:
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
                    with patch.object(cv2, 'VideoCapture', return_value=InertCamera()), \
                            patch.object(n02_camera.tempfile, 'gettempdir', return_value=str(root)), \
                            patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(root)}):
                        n02_camera.main(['--start', '--camera-index', '1', '--inventory-config', str(camera_config),
                                         '--mqtt-settings', str(camera_settings)])
                except Exception as exc:
                    if not stopped.is_set():
                        failures.append(str(exc))

            camera = threading.Thread(target=camera_run, daemon=True)
            camera.start()
            cleanup.callback(camera.join, 5)
            cleanup.callback(stopped.set)

            def change_scene(evidence):
                if len(probe.confirmations) == 1:
                    fixture.image = occupied
                elif len(probe.confirmations) == 2:
                    fixture.image = empty

            probe = Phase1ShelfProbe(camera_id=CAMERA)
            token = dotenv_values(controller_settings)['AGV_TWIN_UNREAL_TOKEN']
            report = run_probe(probe, web_port=web_port, timeout=35, unreal_token=token, on_step=change_scene)
            self.assertTrue(report['passed'])
            self.assertEqual([record['state'] for record in report['confirmations']], ['empty', 'occupied', 'empty'])
            self.assertEqual([record['native_message']['occupied'] for record in report['confirmations']], [False, True, False])
            self.assertEqual(report['confirmations'][1]['native_message']['product_type'], 'Milk')
            _wait(lambda: _get(base + '/control/status')['vision']['slots'] == ['ok'] * 4,
                  services, 10, 'legacy N02 marker telemetry')
            status = _get(base + '/live/status')
            self.assertFalse(status['dispatch_enabled'])
            self.assertEqual(status['robots'], {})
            self.assertEqual(status['routes'], [])
            self.assertEqual(status['inventory']['jobs'], [])
            self.assertEqual(status['inventory']['claims'], [])
            stopped.set()
            camera.join(5)
            self.assertTrue(released.is_set())
            self.assertFalse(failures)
            _wait(lambda: next(row for row in _get(base + '/live/status')['inventory']['slots']
                               if row['slot_id'] == 5)['state'] == 'unknown', services, 12, 'camera freshness expiry')


if __name__ == '__main__':
    unittest.main()
