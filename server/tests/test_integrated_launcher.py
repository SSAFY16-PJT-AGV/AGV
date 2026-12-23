"""Exercise field launch arguments and worker plans without connecting devices or starting services."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import venv

from server.tools import field_session as field


class IntegratedLauncherTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = root / '새 세션'
        self.folder.mkdir()
        (self.folder / 'session.json').write_text(json.dumps({'editor_port': 8790}), encoding='utf8')
        self.broker = root / 'mqtt-tools' / 'mosquitto.exe'
        self.broker.parent.mkdir()
        self.broker.touch()
        self.enterContext(patch.dict(os.environ, AGV_TRANSIT_MOSQUITTO=str(self.broker),
                                     AGV_TRANSIT_FOLDER='inherited'))
        self.env = {**os.environ, 'AGV_SESSION_SSH': 'test-ssh', 'SSH_AUTH_SOCK': 'test-agent'}
        self.devices = {'PI_SSH_TARGET': 'unit@pi.invalid', 'PI_MQTT_PORT': '1883',
                        'JETSON_01_SSH_TARGET': 'unit@one.invalid'}
        self.spawn = self.enterContext(patch.object(subprocess, 'Popen'))
        self.settings = self.enterContext(patch.object(field.session_ssh, 'load_settings',
                                                       return_value=self.devices))
        self.enterContext(patch.object(field.pi_control, 'check_ports'))
        self.enterContext(patch.object(field.pi_control, 'WEB', field.pi_control.WEB))
        self.enterContext(patch.object(field, 'ensure_unreal'))
        self.agent = Mock()
        self.agent.poll.side_effect = [None, None, 1]
        self.enterContext(patch.object(field.session_ssh, 'unlocked',
                                       return_value=nullcontext((self.env, self.agent))))
        self.enterContext(patch.object(field, 'dashboard_ready', return_value=True))
        self.enterContext(patch.object(field.webbrowser, 'open'))
        self.enterContext(patch.object(field.time, 'sleep'))
        self.viewer = self.enterContext(patch.object(field, 'viewer'))

    def run_cli(self):
        with patch.object(sys, 'argv', ['field_session', 'integrated', '--transit-folder', str(self.folder)]):
            try:
                return field.main()
            except SystemExit as exc:
                return exc.code

    def test_menu_and_cli_use_same_explicit_integrated_session(self):
        with patch.object(sys, 'argv', ['field_session']), patch.object(field, 'live') as live, \
                patch('builtins.input', side_effect=['9', '', '9', '"' + str(self.folder) + '"', '0']):
            self.assertEqual(field.main(), 0)
        live.assert_called_once_with('live', transit=field.transit_environment(self.folder))
        self.spawn.assert_not_called()

    def test_one_command_server_no_second_camera_or_server_restart(self):
        # A dead command server must end the session. Observers remain reconnectable.
        def launch(cmd, **kwargs):
            return Mock(poll=Mock(return_value=1 if 'server.main:app' in cmd else None))
        self.spawn.side_effect = launch
        self.assertEqual(self.run_cli(), 1)
        self.assertIn('자동 재시작', self.errors.getvalue())
        self.assertEqual(self.agent.poll.call_count, 2)
        self.assertEqual(self.spawn.call_count, 3)
        tunnel, server, sensor = self.spawn.call_args_list
        self.assertIn('127.0.0.1:11883:127.0.0.1:1883', tunnel.args[0])
        self.assertIn('server.tools.jetson_esp32', sensor.args[0])
        self.assertIn('server.main:app', server.args[0])
        self.assertIn('8790', server.args[0])
        env = server.kwargs['env']
        self.assertEqual(env['AGV_TRANSIT_FOLDER'], str(self.folder.resolve()))
        self.assertEqual(env['AGV_TRANSIT_MOSQUITTO'], str(self.broker.resolve()))
        self.assertEqual(env['AGV_FIELD_SESSION'], '1')
        self.assertEqual(env['MQTT_PORT'], '11883')
        self.viewer.assert_called_once_with(8790, env['AGV_TWIN_UNREAL_TOKEN'], True)
        for child in (sensor, tunnel):
            self.assertNotIn('AGV_TRANSIT_FOLDER', child.kwargs['env'])
            self.assertNotIn('AGV_TRANSIT_MOSQUITTO', child.kwargs['env'])

    def test_transit_server_owns_one_worker_and_cannot_inherit_reload_or_disable_lifespan(self):
        overrides = dict(UVICORN_RELOAD='true', UVICORN_LIFESPAN='off', UVICORN_WORKERS='4',
                         WEB_CONCURRENCY='3', uvicorn_env_file='other.env')
        workers = field.services('live', self.devices, {**self.env, **overrides}, 'token',
                                 transit=field.transit_environment(self.folder))
        server, = (child for child in workers if 'server.main:app' in child.cmd)
        self.assertFalse(overrides.keys() & server.env.keys())
        self.assertNotIn('--reload', server.cmd)
        self.assertEqual(server.cmd[server.cmd.index('--workers') + 1], '1')
        self.assertFalse(server.restart)

    def test_default_launcher_ignores_inherited_transit_settings(self):
        workers = field.services('live', self.devices, self.env, 'token')
        self.assertTrue(any('server.tools.jetson_patch' in child.cmd for child in workers))
        for worker in workers:
            self.assertNotIn('AGV_TRANSIT_FOLDER', worker.env)
            self.assertNotIn('AGV_TRANSIT_MOSQUITTO', worker.env)

    def test_mismatched_robot_refuses_command_service(self):
        self.devices['AGV_JETSON_01'] = 'physical-2'
        self.assertEqual(self.run_cli(), 1)
        self.assertIn('physical-1', self.errors.getvalue())
        self.spawn.assert_not_called()

    def test_default_broker_is_local_to_this_checkout(self):
        with patch.object(field, 'ROOT', self.folder.parent), patch.dict(os.environ):
            del os.environ['AGV_TRANSIT_MOSQUITTO']
            broker = self.folder.parent / '.venv' / 'mqtt-tools' / 'mosquitto.exe'
            broker.parent.mkdir(parents=True)
            broker.touch()
            self.assertEqual(field.transit_environment(self.folder)['AGV_TRANSIT_MOSQUITTO'],
                             str(broker.resolve()))

    def test_stale_folder_wrong_port_and_missing_broker_fail_before_device_setup(self):
        for marker in ('STOP', 'local.key', 'submitted.json', 'arrivals.jsonl', 'broker.log'):
            with self.subTest(marker=marker):
                (self.folder / marker).touch()
                self.assertEqual(self.run_cli(), 1)
                (self.folder / marker).unlink()
        self.broker.unlink()
        self.assertEqual(self.run_cli(), 1)
        self.broker.touch()
        (self.folder / 'session.json').write_text('{"editor_port": 18767}', encoding='utf8')
        self.assertEqual(self.run_cli(), 1)
        self.settings.assert_not_called()
        self.spawn.assert_not_called()

    def test_no_implicit_transit_via_environment_or_observer_mode(self):
        for args in (['integrated'], ['web', '--transit-folder', str(self.folder)]):
            with patch.object(sys, 'argv', ['field_session', *args]), self.assertRaises(SystemExit) as exc:
                field.main()
            self.assertEqual(exc.exception.code, 2)
        self.settings.assert_not_called()
        self.spawn.assert_not_called()


@unittest.skipUnless(os.name == 'nt', 'Windows launcher')
class IntegratedCmdTests(unittest.TestCase):
    def test_wrapper_passes_the_callers_folder_as_one_absolute_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            session = directory / '새 세션'
            session.mkdir()
            root = directory / '관제 PC'
            tools = root / 'server/tools'
            tools.mkdir(parents=True)
            for name in ('AGV.cmd', 'START-INTEGRATED.cmd'):
                shutil.copy2(field.ROOT / name, root)
            # Only the argument echo stub runs. No package installation or real services.
            venv.EnvBuilder(with_pip=False).create(root / '.venv')
            (tools / 'field_setup.py').touch()
            (tools / 'field_session.py').write_text(
                'import json, sys; print(json.dumps(sys.argv[1:]))', encoding='ascii')
            for args, code in (([], 2), ([session.name], 0), ([session.name + "\\"], 0),
                               ([session.name, 'extra'], 2)):
                result = subprocess.run(['cmd.exe', '/d', '/c', 'call', '관제 PC\\START-INTEGRATED.cmd', *args],
                                        cwd=directory, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
                if not code:
                    mode, flag, folder = json.loads(result.stdout)
                    self.assertEqual((mode, flag), ('integrated', '--transit-folder'))
                    self.assertEqual(Path(folder), session)
