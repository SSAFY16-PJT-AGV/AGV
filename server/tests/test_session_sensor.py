"""Exercise both ESP32 modes without a broker, SSH connection or serial port."""
import ast
import io
import json
from pathlib import Path
import signal
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from server.tools import jetson_esp32 as sensor


TARGET = 'user@jetson-host'
PORT = '/dev/ttyACM0'


class SensorSessionTests(unittest.TestCase):
    def setUp(self):
        self.batch = MagicMock(side_effect=lambda args: ['session-ssh', *args[1:]])
        self.enterContext(patch.dict(sys.modules, {
            'server.tools.session_ssh': SimpleNamespace(batch=self.batch)}))
        self.enterContext(patch.object(sensor, 'dotenv_values', return_value={'JETSON_01_SSH_TARGET': TARGET}))
        self.client = self.enterContext(patch.object(sensor.mqtt, 'Client'))
        self.popen = self.enterContext(patch.object(sensor.subprocess, 'Popen'))
        self.ssh = self.popen.return_value.__enter__.return_value
        self.ssh.stdin = io.BytesIO()
        self.ssh.poll.return_value = 1
        self.output = self.enterContext(patch('sys.stdout', new_callable=io.StringIO))
        self.enterContext(patch('sys.stderr', new_callable=io.StringIO))
        self.clock = self.enterContext(patch.object(sensor, 'time'))
        self.clock.monotonic.return_value = 50
        self.enterContext(patch.object(sensor, 'ROOT', Path('nonexistent-test-folder')))

    def input_lines(self, *rows):
        self.ssh.stdout = io.BytesIO(b''.join(
            b'ESP32 ' + json.dumps(row).encode('ascii') + b'\n' for row in rows))

    def test_sensor_only_session_has_no_mqtt_or_interactive_auth(self):
        self.input_lines(dict(ports=[PORT]), dict(value='12.34'), dict(value='UNKNOWN'))
        with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
            sensor.main(['--sensor-only', '--session'])
        self.assertEqual(self.output.getvalue(), '12.34\nUNKNOWN\n')
        self.client.assert_not_called()
        self.batch.assert_called_once()
        args = self.popen.call_args.args[0]
        self.assertEqual((args[0], args[-2]), ('session-ssh', TARGET))
        self.assertIn('-T', args)
        self.assertNotIn('sudo', args[-1])
        self.assertNotIn('cd ', args[-1])
        self.assertIn('StrictHostKeyChecking=yes', args)
        self.assertNotIn(b'agv/explore', self.ssh.stdin.getvalue())

    def test_session_cannot_request_group_and_normal_reader_is_separate(self):
        with self.assertRaises(SystemExit):
            sensor.main(['--session', '--usb-group-once'])
        self.popen.assert_not_called()
        args, _ = sensor.sensor_command(TARGET, stream=True)
        self.assertIn('-tt', args)
        self.assertIn('sudo', args[-1])
        self.batch.assert_not_called()

    def test_default_mqtt_payload_and_cleanup(self):
        self.input_lines(dict(ports=[PORT]), dict(value='12.34'), dict(value='UNKNOWN'))
        client = self.client.return_value
        client.is_connected.return_value = True
        client.publish.return_value.rc = 0
        with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
            sensor.main([])
        self.batch.assert_not_called()
        client.connect_async.assert_called_once_with(sensor.HOST, sensor.TUNNEL, keepalive=20)
        self.assertEqual(len(client.publish.call_args_list), 2)
        for sent, value in zip(client.publish.call_args_list, ['12.34', 'UNKNOWN']):
            self.assertEqual(sent.args[0], 'agv/physical-1/risk_sensor')
            self.assertEqual(json.loads(sent.args[1]), {'distance_cm': value})
            self.assertEqual(sent.kwargs, dict(qos=0, retain=False))
        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()

    def test_sensor_only_keeps_unknown_but_reports_distinct_causes(self):
        self.input_lines(dict(ports=[PORT]), dict(value='12.34'), dict(value='UNKNOWN'),
                         dict(value='199'), dict(status='silent'), dict(value='2.00'))
        self.clock.monotonic.side_effect = [0, 1, 1.81, 1.81, 1.9,
                                            2, 2.1, 2.1, 2.2, 3, 3.1, 3.1, 3.2,
                                            4, 4.99, 4.99, 5, 5.1, 5.2, 5.2, 5.3, 6]
        with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
            sensor.main(['--session', '--sensor-only'])
        self.assertEqual(self.output.getvalue(), 'UNKNOWN\n' * 4 + '2.00\n')
        diagnostic = sys.stderr.getvalue()
        for reason in ('응답 지연', '장치 원문 UNKNOWN', '범위 밖', '완전한 새 직렬 입력 없음'):
            self.assertIn(reason, diagnostic)
        self.client.assert_not_called()

    def test_invalid_numeric_distance_is_unknown_on_mqtt(self):
        self.input_lines(dict(ports=[PORT]), dict(value='1.99'), dict(value='199'),
                         dict(value='2'), dict(value='198.99'))
        client = self.client.return_value
        client.is_connected.return_value = True
        client.publish.return_value.rc = 0
        with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
            sensor.main([])
        values = [json.loads(call.args[1])['distance_cm'] for call in client.publish.call_args_list]
        self.assertEqual(values, ['UNKNOWN', 'UNKNOWN', '2', '198.99'])

    def test_silent_reader_exits_but_unknown_is_an_input(self):
        self.input_lines(dict(ports=[PORT]), dict(value='UNKNOWN'), dict(status='silent'))
        self.clock.monotonic.side_effect = [0, 3, 3.1, 3.1, 3.2, 6.2, 7.2, 7.2]
        with self.assertRaisesRegex(RuntimeError, '4초'):
            sensor.main(['--session', '--sensor-only'])
        self.assertEqual(self.output.getvalue(), 'UNKNOWN\n')

    def test_device_errors_are_actionable_and_do_not_start_mqtt(self):
        for error, text in [('PermissionError', '권한'), ('USB disconnected', '케이블'),
                            ('Multiple USB serial devices', '한 대'), ('USB serial device already in use', '사용 중')]:
            with self.subTest(error=error):
                self.input_lines(dict(error=error))
                with self.assertRaisesRegex(RuntimeError, text):
                    sensor.main(['--session'])
        self.client.assert_not_called()

    def test_jetson_reader_rejects_missing_ambiguous_or_busy_ports_before_open(self):
        _, source = sensor.sensor_command(TARGET)
        ast.parse(source, feature_version=(3, 6))
        ast.parse(sensor.READER, feature_version=(3, 6))
        for ports, busy, expected in [([], False, 'No USB serial device'),
                                      ([PORT, '/dev/ttyUSB1'], False, 'Multiple USB serial devices'),
                                      ([PORT], True, 'USB serial device already in use'),
                                      ([PORT], False, 'PermissionError')]:
            with self.subTest(ports=ports, busy=busy):
                fake_os, glob = MagicMock(), MagicMock()
                fake_os.readlink.return_value = PORT
                fake_os.open.side_effect = PermissionError(13, 'denied')
                glob.glob.side_effect = [[], ports, ['fd'] if busy else []]
                with patch.dict(sys.modules, dict(os=fake_os, glob=glob, termios=MagicMock(), fcntl=MagicMock())):
                    exec(source, {})
                result = json.loads(self.output.getvalue().splitlines()[-1].removeprefix('ESP32 '))
                self.assertEqual(result['error'], expected)
                if expected != 'PermissionError':
                    fake_os.open.assert_not_called()

    def test_jetson_reader_discards_queued_and_partial_serial_input(self):
        _, source = sensor.sensor_command(TARGET)
        fd = 7
        fake_os = MagicMock(O_RDONLY=0, O_NONBLOCK=1, O_NOCTTY=2)
        fake_os.open.return_value = fd
        fake_os.read.side_effect = [b'34.5\n', b'8.75\n', b'12.3\n']
        glob = MagicMock()
        glob.glob.side_effect = [[], [PORT], []]
        termios = MagicMock(CS8=1, CLOCAL=2, CREAD=4, VMIN=0, VTIME=1)
        termios.tcgetattr.side_effect = lambda *args: [0]*6 + [[0]*32]
        select = MagicMock()
        readable = ([fd], [], [])
        silent = ([], [], [])
        select.select.side_effect = [readable, readable, silent, readable, silent]
        with patch.dict(sys.modules, dict(os=fake_os, glob=glob, termios=termios,
                                          fcntl=MagicMock(LOCK_EX=1, LOCK_NB=2), select=select,
                                          time=self.clock)), \
                patch.object(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(b'READ\nREAD\n'))), \
                patch.object(signal, 'alarm', create=True):
            exec(source, {})
        reports = [json.loads(line.removeprefix('ESP32 ')) for line in self.output.getvalue().splitlines()]
        self.assertEqual([row.get('value') for row in reports], [None, '8.75', None])
        self.assertEqual(reports[-1]['status'], 'silent')
        self.assertEqual(termios.tcflush.call_count, 3)  # Open, plus every acquisition.
