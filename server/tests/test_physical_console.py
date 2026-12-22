"""No external connections, interactive prompts, motor commands or simulation."""
import io
import os
import subprocess
import unittest
from contextlib import contextmanager, redirect_stdout
from unittest.mock import Mock, patch

from server.tools import field_session as field


class PhysicalConsoleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.session = field.OperatorSession()
        self.addCleanup(self.session.close)

    def test_only_field_modes_and_no_fallback_to_live(self):
        self.assertEqual({key: item[0] for key, item in field.MODES.items()},
                         {'1':'live','2':'web','3':'sensor','6':'register','7':'prepare','9':'doctor'})
        with patch.object(field, 'live') as start, patch.object(field, 'ensure_unreal') as ue:
            for mode in ('demo', 'risk-demo', 'check', 'logistics', 'other'):
                with self.assertRaises(ValueError):
                    field.execute(mode, self.session)
            start.assert_not_called()
            ue.assert_not_called()

    def test_authentication_lives_until_console_exit_not_mode_switch(self):
        calls = []
        @contextmanager
        def login():
            calls.append('enter')
            try:
                yield {'SSH_AUTH_SOCK':'mock'}, Mock(poll=Mock(return_value=None))
            finally:
                calls.append('stop')
        verify = self.enterContext(patch.object(field.session_ssh, 'verify_registered_access'))
        validate = self.enterContext(patch.object(field.session_ssh, 'validate_targets'))
        self.enterContext(patch.object(field.session_ssh, 'unlocked', side_effect=login))
        first = self.session.authenticate({}, True)
        second = self.session.authenticate({}, False)
        self.assertIs(first[0], second[0])
        self.assertIs(first[1], second[1])
        self.assertEqual(calls, ['enter'])
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(validate.call_count, 2)
        first[1].poll.return_value = 1
        self.session.authenticate({}, False)
        self.assertEqual(calls, ['enter','stop','enter'])
        with patch.object(field.session_ssh, 'setup'):
            field.execute('register', self.session)
        self.assertEqual(calls, ['enter','stop','enter','stop'])

    def test_rejected_target_never_prompts_for_a_key(self):
        with patch.object(field.session_ssh, 'validate_targets', side_effect=ValueError('wrong IP')), \
             patch.object(field.session_ssh, 'unlocked') as login:
            with self.assertRaisesRegex(ValueError, 'wrong IP'):
                self.session.authenticate({}, False)
            login.assert_not_called()

    def test_quit_releases_each_worker_but_keeps_private_login(self):
        session = Mock()
        agent = Mock(poll=Mock(return_value=None))
        session.authenticate.return_value = ({},agent)
        workers = [Mock() for _ in range(4)]
        game = Mock(poll=Mock(return_value=None))
        self.enterContext(patch.object(field.session_ssh,'load_settings',return_value={}))
        self.enterContext(patch.object(field.pi_control,'check_ports'))
        self.enterContext(patch.object(field,'services',return_value=workers))
        self.enterContext(patch.object(field,'tick_services',return_value=True))
        self.enterContext(patch.object(field,'dashboard_ready',return_value=True))
        self.enterContext(patch.object(field,'console_key',side_effect=['','u','u','q']))
        self.enterContext(patch.object(field.time,'sleep'))
        self.enterContext(patch.object(field,'ensure_unreal'))
        browser = self.enterContext(patch.object(field.webbrowser,'open'))
        viewer = self.enterContext(patch.object(field,'viewer',return_value=game))
        stop = self.enterContext(patch.object(field.pi_control,'stop'))
        field.live('web', session)
        browser.assert_called_once()
        viewer.assert_called_once()
        stop.assert_called_once_with(game)
        for worker in workers:
            worker.stop.assert_called_once()
        session.close.assert_not_called()

    def test_session_reader_receives_graceful_signal_and_bounded_fallback(self):
        if os.name != 'nt':
            self.skipTest('Windows process group')
        worker = field.Worker('ESP32',['python','--session'],{})
        with patch.object(subprocess,'Popen') as start, patch.object(field.pi_control,'stop') as stop:
            worker.tick(0)
            self.assertEqual(start.call_args.kwargs['creationflags'],subprocess.CREATE_NEW_PROCESS_GROUP)
            reader = worker.process
            reader.poll.return_value = None
            worker.stop()
            reader.send_signal.assert_called_once_with(field.signal.CTRL_BREAK_EVENT)
            stop.assert_not_called()
            reader.wait.side_effect = subprocess.TimeoutExpired('worker', 5)
            worker.stop()
            stop.assert_called_once_with(reader)

    def test_web_status_distinguishes_ssh_mqtt_and_unknown(self):
        with patch.object(field.HTTP,'open') as read:
            self.assertIn('터널',field.connection_status(False))
            read.assert_not_called()
            read.side_effect = [io.BytesIO(field.json.dumps(data).encode()) for data in [
                {'pi':'MQTT 연결 대기'}, {'pi':'MQTT 연결됨','sensor':'UNKNOWN · 측정 불가'},
                {'pi':'MQTT 연결됨','sensor':'35.3 cm'}]]
            self.assertIn('Mosquitto',field.connection_status(True))
            self.assertIn('UNKNOWN',field.connection_status(True))
            self.assertIn('거리 수신',field.connection_status(True))

    def test_viewer_requests_only_real_observations(self):
        with patch.object(field,'launch') as launch, patch.object(field,'_default_editor'):
            field.viewer(8790,'token')
            env = launch.call_args.args[2]
            self.assertEqual(env['AGV_TWIN_SHOW_OBSERVATIONS'],'1')
            self.assertEqual(env['AGV_TWIN_URL'],'ws://127.0.0.1:8790/ws/digital-twin')
