"""Operator session tests. No subprocess, device, browser or network access."""
from contextlib import nullcontext, redirect_stdout
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from server.tools import field_rehearsal, field_session as field, field_status, live_continuous_demo, session_ssh as ssh


SESSION = {'AGV_SESSION_SSH': 'test-ssh', 'SSH_AUTH_SOCK': 'test-agent'}
DEVICES = {'JETSON_01_SSH_TARGET': 'unit@jetson.invalid', 'PI_SSH_TARGET': 'unit@pi.invalid',
           'PI_MQTT_PORT': '1883', 'AGV_JETSON_01': 'tank-one'}
INHERITED = {'MQTT_HOST': 'external.invalid', 'MQTT_PASSWORD': 'stale', 'HTTP_PROXY': 'proxy.invalid',
             'AGV_LIVE_DEMO': '1', 'AGV_SIM_CONFIG': 'old', 'AGV_OBSERVATION_API_TOKEN': 'old',
             'AGV_TWIN_URL': 'ws://external.invalid', 'AGV_TWIN_SHOW_OBSERVATIONS': '1'}


class FieldSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.popen = self.enterContext(patch.object(subprocess, 'Popen'))
        self.browser = self.enterContext(patch.object(field.webbrowser, 'open'))
        self.http = self.enterContext(patch.object(field.HTTP, 'open'))

    def test_batch_is_key_only_known_hosts_only_and_needs_an_agent(self):
        original = field.pi_control.ssh_args(DEVICES)
        for missing in SESSION:
            env = dict(SESSION)
            del env[missing]
            with self.assertRaises(RuntimeError):
                ssh.batch(original, env)
        args = ssh.batch(original, SESSION)
        self.assertEqual(args[0], SESSION['AGV_SESSION_SSH'])
        self.assertEqual(args[-1], DEVICES['PI_SSH_TARGET'])
        self.assertNotIn('StrictHostKeyChecking=ask', args)
        for value in ('BatchMode=yes', 'StrictHostKeyChecking=yes', 'ForwardAgent=no',
                      'IdentitiesOnly=yes', 'PreferredAuthentications=publickey',
                      'HostKeyAlgorithms=ssh-ed25519', 'ExitOnForwardFailure=yes'):
            self.assertIn(value, args)
        self.assertEqual(args[args.index('-L') + 1], '127.0.0.1:11883:127.0.0.1:1883')
        self.assertNotIn('-R', args)
        self.assertIn('StrictHostKeyChecking=ask', original)

    def test_hosts_are_validated_before_start_and_sensor_needs_no_pi(self):
        with patch.object(ssh, 'dotenv_values') as read:
            read.return_value = {'JETSON_01_SSH_TARGET': DEVICES['JETSON_01_SSH_TARGET']}
            self.assertEqual(ssh.load_settings(sensor_only=True), read.return_value)
            with self.assertRaises(ValueError):
                ssh.load_settings()
            for key, bad in [('JETSON_01_SSH_TARGET', '-o@host'), ('JETSON_01_SSH_TARGET', 'x@y;z'),
                             ('PI_SSH_TARGET', 'unit@pi.invalid -R 9'), ('PI_MQTT_PORT', '65536')]:
                read.return_value = {**DEVICES, key: bad}
                with self.subTest(key=key), self.assertRaises(ValueError):
                    ssh.load_settings()
        self.popen.assert_not_called()

    def test_unlock_uses_one_private_agent_and_closes_it_on_error(self):
        self.enterContext(patch.dict(os.environ, SSH_AUTH_SOCK='inherited', SSH_ASKPASS='inherited'))
        self.enterContext(patch.object(ssh, 'KEY', Mock()))
        self.enterContext(patch.object(ssh, 'git_bin', return_value=Path('mock-git')))
        run = self.enterContext(patch.object(subprocess, 'run'))
        run.return_value.returncode = 1  # ssh-add -l with no identities loaded.
        self.popen.return_value.poll.return_value = None
        stop = self.enterContext(patch.object(ssh, 'stop'))
        with self.assertRaisesRegex(RuntimeError, 'worker error'):
            with ssh.unlocked() as (env, agent):
                self.assertIs(agent, self.popen.return_value)
                self.assertNotEqual(env['SSH_AUTH_SOCK'], 'inherited')
                self.assertNotIn('SSH_ASKPASS', env)
                self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'never')
                self.assertEqual(os.environ['SSH_AUTH_SOCK'], 'inherited')
                self.assertEqual(run.call_count, 2)
                self.assertTrue(run.call_args.kwargs['check'])
                raise RuntimeError('worker error')
        stop.assert_called_once_with(self.popen.return_value)

    def test_server_requires_explicit_observation_only_config(self):
        spec = {'dispatch_enabled': False, 'auto_observe': False, 'robots': {}}
        for key, bad in [('dispatch_enabled', True), ('auto_observe', True), ('auto_observe', 0),
                         ('robots', {'tank-one': {}}), ('robots', []), ('dispatch_enabled', None)]:
            config = Mock()
            config.read_text.return_value = json.dumps({**spec, key: bad})
            with self.subTest(key=key, value=bad), self.assertRaises(ValueError):
                field.server_env({}, 'token', config=config)
        self.popen.assert_not_called()

    def test_live_and_web_start_only_local_observers_and_tunnel(self):
        for mode in ('web', 'live'):
            tunnel, api, camera, sensor = field.services(mode, DEVICES, {**INHERITED, **SESSION}, 'new')
            self.assertIn('BatchMode=yes', tunnel.cmd)
            self.assertEqual(api.cmd[api.cmd.index('--host') + 1], '127.0.0.1')
            self.assertEqual(api.cmd[api.cmd.index('--port') + 1], '8790')
            self.assertEqual(api.env['AGV_LIVE_CONFIG'], str(field.CONFIG.resolve()))
            self.assertEqual(api.env['AGV_TWIN_UNREAL_TOKEN'], 'new')
            self.assertEqual(api.env['AGV_JETSON_01'], 'tank-one')
            self.assertEqual((api.env['MQTT_HOST'], api.env['MQTT_PORT']), ('127.0.0.1', '11883'))
            for setting in ('AGV_RISK_PHYSICAL', 'AGV_N02_CAMERA', 'AGV_MAP_TRACKING',
                            'AGV_PASSIVE_PATCH', 'AGV_FIELD_SESSION', 'PYTHON_DOTENV_DISABLED'):
                self.assertEqual(api.env[setting], '1')
            self.assertFalse((set(INHERITED) - {'MQTT_HOST'}) & api.env.keys())
            self.assertIn('server.tools.jetson_patch', camera.cmd)
            self.assertNotIn('--loop-forward', camera.cmd)
            self.assertIn('server.tools.jetson_esp32', sensor.cmd)
            for worker in (sensor, camera):
                self.assertIn('--session', worker.cmd)
                self.assertNotIn('--usb-group-once', worker.cmd)
                self.assertNotIn('--enable-motors', worker.cmd)
                self.assertEqual(worker.env['SSH_AUTH_SOCK'], SESSION['SSH_AUTH_SOCK'])
                self.assertNotIn('AGV_TWIN_UNREAL_TOKEN', worker.env)
        configured = dict(DEVICES, AGV_JETSON_01='physical-1', AGV_LOOP_FORWARD='1')
        self.assertNotIn('--loop-forward', field.services('web', configured, SESSION, 'new')[2].cmd)
        configured.update(AGV_RANGE_CALIBRATION_TARGET=DEVICES['JETSON_01_SSH_TARGET'],
                          AGV_RANGE_CALIBRATION_ROBOT='physical-1')
        self.assertIn('--loop-forward', field.services('web', configured, SESSION, 'new')[2].cmd)
        self.assertNotIn('--loop-forward', field.services(
            'web', dict(configured, JETSON_01_SSH_TARGET='unit@other.invalid'), SESSION, 'new')[2].cmd)

    def test_sensor_mode_starts_one_reader_without_pi_mqtt_or_camera(self):
        with patch.object(ssh, 'batch') as tunnel:
            worker, = field.services('sensor', {}, {**INHERITED, **SESSION}, 'unused')
        tunnel.assert_not_called()
        self.assertIn('server.tools.jetson_esp32', worker.cmd)
        self.assertIn('--session', worker.cmd)
        self.assertIn('--sensor-only', worker.cmd)
        self.assertFalse(set(INHERITED) & worker.env.keys())

    def test_worker_backoff_is_bounded_and_resets_after_a_stable_connection(self):
        worker = field.Worker('sensor', ['reader'], {'test': 'yes'})
        self.popen.side_effect = lambda *args, **kwargs: Mock(poll=Mock(return_value=None))
        now = 0
        worker.tick(now)
        self.popen.assert_called_once_with(worker.cmd, env=worker.env, cwd=field.ROOT, stdin=subprocess.DEVNULL)
        for duration, delay in [(1, 1), (1, 2), (1, 4), (1, 8), (1, 15), (1, 15), (31, 1)]:
            process = worker.process
            worker.tick(now + .5)
            self.assertIs(worker.process, process)
            process.poll.return_value = 1
            now += duration
            worker.tick(now)
            self.assertEqual(worker.due, now + delay)
            now += delay
            worker.tick(now - .01)
            self.assertIsNone(worker.process)
            worker.tick(now)
            self.assertIsNotNone(worker.process)
            self.assertIsNot(worker.process, process)
        with patch.object(field.pi_control, 'stop') as stop:
            worker.stop()
            stop.assert_called_once_with(worker.process)

    def test_observation_workers_wait_for_own_tunnel_and_pause_during_loss(self):
        workers = [field.Worker(name, [name], {}) for name in ('pi', 'api', 'camera', 'sensor')]
        tunnel, api, camera, sensor = workers
        self.popen.side_effect = [Mock(pid=pid, poll=Mock(return_value=None)) for pid in range(100, 108)]

        owner = {field.pi_control.TUNNEL: 999, field.WEB: 999}
        with patch.object(field.pi_control, 'listening', side_effect=lambda pid, port: owner[port] == pid), \
                patch.object(field.pi_control, 'stop') as stop:
            self.assertFalse(field.tick_services(workers, 0))
            self.assertEqual(tunnel.process.pid, 100)
            self.assertIsNone(api.process)
            self.assertIsNone(camera.process)
            self.assertIsNone(sensor.process)

            owner.update({field.pi_control.TUNNEL: 100, field.WEB: 101})
            self.assertTrue(field.tick_services(workers, 1))
            old_clients = [worker.process for worker in (api, camera, sensor)]

            tunnel.process.poll.return_value = 1
            owner[field.pi_control.TUNNEL] = 999
            self.assertFalse(field.tick_services(workers, 2))
            self.assertEqual([call.args[0] for call in stop.call_args_list], old_clients)
            self.assertTrue(all(worker.process is None for worker in (api, camera, sensor)))

            self.assertFalse(field.tick_services(workers, 3))
            self.assertEqual(tunnel.process.pid, 104)
            self.assertIsNone(api.process)
            owner.update({field.pi_control.TUNNEL: 104, field.WEB: 105})
            self.assertTrue(field.tick_services(workers, 4))
            self.assertEqual([worker.process.pid for worker in (api, camera, sensor)], [105, 106, 107])

    def test_sensor_only_does_not_require_any_local_listener(self):
        worker = Mock()
        with patch.object(field.pi_control, 'listening') as listening:
            self.assertFalse(field.tick_services([worker], 5, sensor_only=True))
        worker.tick.assert_called_once_with(5)
        listening.assert_not_called()

    def test_login_loss_stops_every_worker_and_missing_unreal_keeps_the_web(self):
        agent = Mock()
        agent.poll.side_effect = [None, None, 1]
        workers = [Mock(), Mock()]
        self.enterContext(patch.object(field.pi_control, 'WEB', field.pi_control.WEB))
        self.enterContext(patch.object(field.pi_control, 'check_ports'))
        self.enterContext(patch.object(field, 'ensure_unreal', side_effect=RuntimeError('not installed')))
        self.enterContext(patch.object(ssh, 'load_settings', return_value=DEVICES))
        self.enterContext(patch.object(ssh, 'unlocked', return_value=nullcontext((SESSION, agent))))
        self.enterContext(patch.object(field.time, 'sleep'))
        self.enterContext(patch.object(field, 'dashboard_ready', return_value=True))
        for index, worker in enumerate(workers):
            worker.process = Mock(pid=100 + index, poll=Mock(return_value=None))
        self.enterContext(patch.object(field.pi_control, 'listening', return_value=True))
        services = self.enterContext(patch.object(field, 'services', return_value=workers))
        viewer = self.enterContext(patch.object(field, 'viewer'))
        with self.assertRaisesRegex(RuntimeError, '인증 세션'):
            field.live('live')
        self.assertEqual(services.call_args.args[0], 'web')
        self.browser.assert_called_once_with('http://127.0.0.1:8790/control/')
        viewer.assert_not_called()
        for worker in workers:
            self.assertEqual(worker.tick.call_count, 2)
            worker.stop.assert_called_once()

    def test_dashboard_discards_stale_distance_and_recovers_after_reconnect(self):
        service = Mock()
        service.snapshot.return_value = {'ready': True}
        service.vision_snapshot.return_value = {'tracking': {'robots': [
            {'robot_id': 'tank-one', 'current_node': 'N02'}]}}
        runtime = SimpleNamespace(mqtt=SimpleNamespace(ready=True))
        state = SimpleNamespace(mqtt_service=service, live_runtime=runtime)
        sample = {'distance': 12.3, 'received_at': 10}
        service.risk_observation.return_value = sample
        with patch.dict(os.environ, AGV_JETSON_01='tank-one'), patch.object(field_status.time, 'monotonic', return_value=10.5):
            self.assertEqual(field_status.status(state)['sensor'], '12.3 cm')
            runtime.mqtt.ready = False
            offline = field_status.status(state)
            self.assertNotIn('N02', offline['camera'])
            self.assertNotIn('12.3', offline['sensor'])
            runtime.mqtt.ready = True
            sample['received_at'] = 9
            self.assertNotIn('12.3', field_status.status(state)['sensor'])
            sample.update(received_at=10.4, distance=None)
            self.assertIn('UNKNOWN', field_status.status(state)['sensor'])
            sample['distance'] = 15.6
            recovered = field_status.status(state)
            self.assertEqual(recovered['sensor'], '15.6 cm')
            self.assertIn('N02', recovered['camera'])

    def test_home_modes_never_open_ssh_and_use_only_the_local_demo_endpoint(self):
        self.enterContext(patch.dict(os.environ, INHERITED))
        self.enterContext(patch.object(field, 'ensure_demo'))
        self.enterContext(patch.object(field, 'ensure_unreal'))
        self.enterContext(patch.object(field, '_default_editor', return_value='fake-editor'))
        launch = self.enterContext(patch.object(field, 'launch'))
        check = self.enterContext(patch.object(field_rehearsal, 'run'))
        for method in ('unlocked', 'load_settings', 'setup', 'batch'):
            self.enterContext(patch.object(ssh, method, side_effect=AssertionError('unexpected SSH')))
        signature = inspect.signature(live_continuous_demo.run)
        run = self.enterContext(patch.object(live_continuous_demo, 'run'))
        field.execute('check')
        check.assert_called_once()
        run.assert_not_called()
        field.execute('demo')
        args = signature.bind(*run.call_args.args, **run.call_args.kwargs)
        args.apply_defaults()
        self.assertEqual(args.arguments['broker_host'], '127.0.0.1')
        self.assertIsNone(args.arguments['mosquitto'])
        self.assertTrue(args.arguments['unreal_auth'])
        args.arguments['launch_twin']()
        self.browser.assert_called_once_with('http://127.0.0.1:18888/control/')
        environment = launch.call_args.args[2]
        self.assertEqual(environment['AGV_TWIN_URL'], 'ws://127.0.0.1:18888/ws/digital-twin')
        self.assertFalse((set(INHERITED) - {'AGV_TWIN_URL'}) & environment.keys())
        self.popen.assert_not_called()
        self.http.assert_not_called()

    def test_drill_publishes_synthetic_observations_only_on_loopback(self):
        client = self.enterContext(patch.object(field_rehearsal.mqtt, 'Client')).return_value
        self.enterContext(patch.object(field_rehearsal, 'wait_until'))
        self.enterContext(patch.object(field_rehearsal.time, 'sleep'))
        read = self.enterContext(patch.object(field_rehearsal, 'read_risk'))
        field_rehearsal.verify(31234, 'http://127.0.0.1:31235', 'fake-ws', Mock(), [(15, 75)])
        client.connect.assert_called_once_with('127.0.0.1', 31234, 10)
        calls = client.publish.call_args_list
        self.assertEqual([call.args[0] for call in calls],
                         ['vision/jetson/drill-one/patch', 'agv/drill-one/risk_sensor'] * 2)
        self.assertTrue(all(call.kwargs['retain'] is False for call in calls))
        self.assertEqual(json.loads(calls[1].args[1]), {'distance_cm': 'UNKNOWN'})
        self.assertEqual(json.loads(calls[3].args[1]), {'distance_cm': '15'})
        read.assert_called_once_with('fake-ws', 15, 75)
        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()
