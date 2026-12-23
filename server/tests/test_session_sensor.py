"""Exercise both ESP32 modes without a broker, SSH connection or serial port."""
import ast
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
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

    def test_locked_snapshot_does_not_stop_mqtt_or_refresh_stale_data(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / '.venv').mkdir()
            previous = root / '.venv/esp32-01.json'
            previous.write_text('{"timestamp":1}', encoding='ascii')
            self.clock.time.return_value = 20
            self.input_lines(dict(ports=[PORT]), dict(value='15.52'), dict(value='UNKNOWN'))
            client = self.client.return_value
            client.is_connected.return_value = True
            client.publish.return_value.rc = 0
            with patch.object(sensor, 'ROOT', root), patch.object(
                    Path, 'replace', side_effect=PermissionError('locked')):
                with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
                    sensor.main([])
            self.assertEqual(client.publish.call_count, 2)
            self.assertEqual(json.loads(previous.read_text())['timestamp'], 1)
            self.assertEqual(list(previous.parent.glob('*.tmp')), [])

    def test_snapshot_recovers_after_sharing_violation(self):
        with TemporaryDirectory() as folder:
            stage = Path(folder) / 'esp32-02.json'
            self.clock.time.return_value = 42
            original = Path.replace
            calls = []
            def replace(src, dst):
                calls.append(dst)
                if len(calls) == 1:
                    raise PermissionError('locked')
                return original(src, dst)
            with patch.object(Path, 'replace', replace):
                self.assertTrue(sensor.write_status(stage, {'value': '17.00'}))
            self.assertEqual(len(calls), 2)
            self.assertEqual(json.loads(stage.read_text()), {'timestamp': 42, 'value': '17.00'})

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

    def test_second_slot_uses_its_own_target_and_nonretained_topic(self):
        self.input_lines(dict(ports=[PORT]), dict(value='15.52'))
        client = self.client.return_value
        client.is_connected.return_value = True
        client.publish.return_value.rc = 0
        with patch.object(sensor, 'dotenv_values', return_value={
                'JETSON_01_SSH_TARGET': TARGET, 'JETSON_02_SSH_TARGET': 'user@second'}):
            with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
                sensor.main(['--slot', '02'])
        self.assertEqual(self.popen.call_args.args[0][-2], 'user@second')
        self.assertNotIn('sudo', self.popen.call_args.args[0][-1])
        client.publish.assert_called_once_with('agv/physical-2/risk_sensor',
            json.dumps({'distance_cm': '15.52'}), qos=0, retain=False)

    def test_second_slot_never_falls_back_to_first_or_borrows_its_session(self):
        with self.assertRaises(ValueError):
            sensor.main(['--slot', '02'])
        with patch.object(sensor, 'dotenv_values', return_value={
                'JETSON_02_SSH_TARGET': TARGET, 'AGV_JETSON_02': 'physical-1'}):
            with self.assertRaises(ValueError):
                sensor.main(['--slot', '02'])
        for mode in ('--session', '--usb-group-once'):
            with self.assertRaises(SystemExit):
                sensor.main(['--slot', '02', mode])
        self.popen.assert_not_called()

    def test_supervised_second_slot_pins_the_registered_address_on_restarts(self):
        settings = dict(JETSON_02_SSH_TARGET='unit@two.invalid', AGV_JETSON_02='physical-2')
        self.enterContext(patch.object(sensor, 'dotenv_values', return_value=settings))
        self.enterContext(patch.dict(sensor.os.environ, AGV_SENSOR_SLOT='02', AGV_SENSOR_TARGET='unit@two.invalid'))
        for change in (dict(JETSON_02_SSH_TARGET='unit@one.invalid'), dict(AGV_JETSON_02='physical-1')):
            with patch.dict(settings, change), self.assertRaises(SystemExit):
                sensor.main(['--session', '--slot', '02'])
        with self.assertRaises(SystemExit):
            sensor.main(['--session'])
        self.popen.assert_not_called()
        self.input_lines(dict(ports=[PORT]), dict(value='25'))
        client = self.client.return_value
        client.is_connected.return_value = True
        client.publish.return_value.rc = 0
        with self.assertRaisesRegex(RuntimeError, 'USB/SSH'):
            sensor.main(['--session', '--slot', '02'])
        args = self.popen.call_args.args[0]
        self.assertEqual((args[0], args[-2]), ('session-ssh', 'unit@two.invalid'))
        self.assertNotIn('sudo', args[-1])
        client.publish.assert_called_once_with('agv/physical-2/risk_sensor',
            json.dumps({'distance_cm': '25'}), qos=0, retain=False)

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
