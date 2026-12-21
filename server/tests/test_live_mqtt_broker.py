"""Optional local broker regression for a robot that connected before the server."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import paho.mqtt.client as mqtt

from server.live_mqtt import LiveMqtt
from server.tests.test_live_mqtt import robot_state
from server.tests.test_twin_broker_integration import (
    connect_publisher, free_port, loopback_environment, stop, stop_publisher,
)


@unittest.skipUnless(os.environ.get('MOSQUITTO_EXE'), 'set MOSQUITTO_EXE for isolated broker test')
class LiveMqttBrokerTests(unittest.TestCase):
    def test_late_server_receives_retained_connection_but_only_live_state(self):
        port = free_port()
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            config = root / 'broker.conf'
            config.write_text(f'listener {port} 127.0.0.1\nallow_anonymous true\nlog_type all\nlog_dest stderr\n',
                              encoding='utf-8')
            log_path = root / 'broker.log'
            log = stack.enter_context(log_path.open('w', encoding='utf-8'))
            process = subprocess.Popen([os.environ['MOSQUITTO_EXE'], '-c', str(config)],
                env=loopback_environment(), stdout=log, stderr=log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            stack.callback(stop, process)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.assertIsNone(process.poll(), 'isolated broker exited before binding')
                if re.search(rb'mosquitto version .* running', log_path.read_bytes()):
                    break
                time.sleep(.05)
            else:
                self.fail('isolated broker did not confirm that it bound the port')

            robot = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
            connected = threading.Event()
            robot.on_connect = lambda _c, _u, _f, reason, _p: connected.set() if not reason.is_failure else None
            connect_publisher(robot, port)
            robot.loop_start()
            stack.callback(stop_publisher, robot)
            self.assertTrue(connected.wait(3))
            info = robot.publish('agv/physical-1/conn', 'online', qos=1, retain=True)
            info.wait_for_publish(timeout=3)
            self.assertTrue(info.is_published())
            info = robot.publish('agv/physical-1/state', json.dumps(robot_state()), qos=0, retain=True)
            info.wait_for_publish(timeout=3)
            self.assertTrue(info.is_published())

            reports = []
            seen_conn = threading.Event()
            seen_state = threading.Event()

            def receive(kind, source, value, generation):
                reports.append((kind, source, value, generation))
                (seen_conn if kind == 'conn' else seen_state).set()

            service = LiveMqtt('127.0.0.1', port, {'physical-1'}, {'N02': 'camera-02'},
                enabled=True, security=(None, None, None), on_message=receive, on_disconnect=lambda _: None)
            stack.callback(service.stop)
            with patch.dict(os.environ, {'NO_PROXY': '127.0.0.1,localhost', 'no_proxy': '127.0.0.1,localhost'}):
                service.start()
            self.assertTrue(seen_conn.wait(4))
            self.assertTrue(service.ready)
            self.assertEqual(reports[0], ('conn', 'physical-1', 'online', service.generation))
            self.assertFalse(seen_state.wait(.2), 'retained robot state must be ignored')

            live = dict(robot_state(), ts=3.)
            info = robot.publish('agv/physical-1/state', json.dumps(live), qos=0, retain=True)
            info.wait_for_publish(timeout=3)
            self.assertTrue(seen_state.wait(4))
            self.assertEqual(reports[-1], ('state', 'physical-1', live, service.generation))


if __name__ == '__main__':
    unittest.main()
