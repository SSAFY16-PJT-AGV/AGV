"""Offline only. Fake sessions contain inert labels, no keys or certificates."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from field02 import transit_station as station
from server.integrated_station import configured_station


class StationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = dict(slot='02', robot_id='physical-2', session='0123456789abcdef',
                        port=28949, host='127.0.0.1', editor_port=8790)
        self.write_session()
        for filename in ('ca.crt', 'server.crt', 'server.key', 'broker.crt', 'broker.key', 'receiver.crt'):
            (self.folder / filename).write_bytes(b'placeholder')
        acl = []
        for role, access in [('server', ('read', 'write')), ('receiver', ('write', 'read'))]:
            acl.append('user ' + role)
            for verb, topics in zip(access, [('state', 'event', 'obs', 'conn'), ('order', 'hold')]):
                acl.extend('topic %s agv/physical-2/%s' % (verb, key) for key in topics)
        (self.folder / 'transit.acl').write_text('\n'.join(acl), encoding='utf8')
        broker = self.folder / 'dummy'
        broker.touch()
        env = dict(AGV_TRANSIT_MOSQUITTO=str(broker), AGV_SIM_CONFIG='foreign', AGV_JETSON_01='wrong',
                   MQTT_HOST='wrong', MQTT_PASSWORD='wrong', AGV_SESSION_SSH='forbidden',
                   SSH_AUTH_SOCK='forbidden', SSLKEYLOGFILE='forbidden', AGV_RISK_SLOT='01')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.settings = dict(PI_SSH_TARGET='pi@pi.invalid', PI_MQTT_PORT='1883',
                             AGV_JETSON_02='physical-2', JETSON_02_SSH_TARGET='jet@jet.invalid')
        self.enterContext(patch.object(station.session_ssh, 'dotenv_values', return_value=self.settings))
        for method in ('setup', 'unlocked', 'batch'):
            self.enterContext(patch.object(station.session_ssh, method, side_effect=AssertionError('SSH forbidden')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('child forbidden')))
        self.enterContext(patch('sys.stdout', io.StringIO()))
        self.enterContext(patch('sys.stderr', io.StringIO()))
        self.http = self.enterContext(patch.object(station, 'HTTPConnection'))
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200
        self.live = dict(robots={}, dispatch_enabled=False, source='live', map_id='mat_ssafy_v3@v0',
                         mqtt=dict(connected=True, ready=True))
        self.response.read.return_value = json.dumps(dict(connected=True, ready=True, live=self.live))
        self.socket = self.enterContext(patch.object(station.socket, 'socket'))
        self.web = self.socket.return_value.__enter__.return_value
        self.serve = self.enterContext(patch.object(station.StationServer, 'run', autospec=True))
        self.viewer = self.enterContext(patch.object(station.field, 'viewer'))
        self.args = ['--transit-folder', str(self.folder), '--no-viewer']

    def write_session(self, **changes):
        cfg = dict(self.cfg, **changes)
        (self.folder / 'session.json').write_text(json.dumps(cfg), encoding='utf8')
        (self.folder / 'mosquitto.conf').write_text(
            'listener {port} {host}\nallow_anonymous false\npersistence false\ncafile ca.crt\n'
            'certfile broker.crt\nkeyfile broker.key\ntls_version tlsv1.2\nrequire_certificate true\n'
            'use_identity_as_username true\nacl_file transit.acl\n'.format(**cfg), encoding='utf8')

    def test_single_owner_with_real_config_validation_but_no_workers(self):
        def inspect(server, sockets):
            self.assertEqual(sockets, [self.web])
            self.assertFalse(server.viewer)
            self.assertEqual(server.config.app, 'server.main:app')
            self.assertEqual((server.config.workers, server.config.proxy_headers), (1, False))
            env = os.environ
            self.assertEqual((env['MQTT_HOST'], env['MQTT_PORT']), ('127.0.0.1', '11883'))
            self.assertEqual((env['AGV_RISK_SLOT'], env['AGV_JETSON_02']), ('02', 'physical-2'))
            self.assertFalse({'AGV_SIM_CONFIG','AGV_JETSON_01','MQTT_PASSWORD','SSH_AUTH_SOCK',
                              'AGV_SESSION_SSH','SSLKEYLOGFILE'} & set(env))
            cfg = Path(env['AGV_LIVE_CONFIG'])
            self.assertEqual(cfg.parent, self.folder / 'station-02')
            spec = json.loads(cfg.read_bytes())
            self.assertEqual(Path(spec['map_file']), station.field.ROOT / 'maps/mat_ssafy_v3.json')
            self.assertEqual((spec['route_database'], spec['inventory_database']),
                             ('routes.sqlite3', 'inventory.sqlite3'))
            runtime = SimpleNamespace(robots=spec['robots'], dispatch_enabled=spec['dispatch_enabled'],
                                      auto_observe=spec['auto_observe'], operation_logs=SimpleNamespace(source='live'))
            service = configured_station(runtime)
            self.assertEqual((service.base, service.view.robot), ('agv/physical-2/', 'AGV_02'))
            self.assertFalse(service.m.sent)
            self.assertIsNone(service.broker)

        self.serve.side_effect = inspect
        self.assertEqual(station.main(self.args), 0)
        self.serve.assert_called_once()
        self.viewer.assert_not_called()
        self.web.bind.assert_called_once_with(('127.0.0.1', 8790))
        self.http.assert_called_once_with('127.0.0.1', 8788, timeout=3)
        self.http.return_value.request.assert_called_once_with('GET', '/control/status')
        self.http.return_value.close.assert_called_once()
        self.assertEqual(os.environ['MQTT_HOST'], 'wrong')
        self.assertFalse((self.folder / 'local.key').exists())
        self.assertEqual(station.main(self.args), 1)
        self.serve.assert_called_once()

    def test_wrong_identity_old_session_unsafe_broker_and_reserved_port_are_rejected(self):
        for changes in (dict(slot='01'), dict(robot_id='physical-1'), dict(editor_port=8788), dict(session='test'),
                        dict(host='0.0.0.0'), dict(port=11883), dict(port=8788)):
            with self.subTest(changes=changes):
                self.write_session(**changes)
                self.assertEqual(station.main(self.args), 1)
        self.write_session()
        for name in ('local.key', 'submitted.json', 'receiver.key', 'broker.log', 'STOP', 'progress.jsonl'):
            path = self.folder / name
            path.touch()
            self.assertEqual(station.main(self.args), 1)
            path.unlink()
        for name, text in [('transit.acl', 'topic read agv/physical-1/state'),
                           ('mosquitto.conf', 'allow_anonymous true'), ('server.crt', '')]:
            path = self.folder / name
            saved = path.read_bytes()
            path.write_text(text, encoding='utf8')
            self.assertEqual(station.main(self.args), 1)
            path.write_bytes(saved)
        self.settings['JETSON_02_SSH_TARGET'] = 'someone@pi.invalid'
        self.assertEqual(station.main(self.args), 1)
        self.serve.assert_not_called()
        self.assertFalse((self.folder / 'station-02').exists())

    def test_local_dispatch_or_different_map_is_rejected_before_writing(self):
        config = self.folder / 'passive.json'
        spec = json.loads(station.field.CONFIG.read_bytes())
        spec['map_file'] = str(station.field.ROOT / 'maps/mat_ssafy_v3.json')
        with patch.object(station.field, 'CONFIG', config):
            for changes in (dict(dispatch_enabled=True), dict(robots={'physical-2': {}}),
                            dict(auto_observe=True), dict(map_file='session.json')):
                config.write_text(json.dumps(dict(spec, **changes)), encoding='utf8')
                self.assertEqual(station.main(self.args), 1)
        self.serve.assert_not_called()
        self.assertFalse((self.folder / 'station-02').exists())

    def test_no_action_on_conflict_wrong_map_dispatch_or_missing_tunnel(self):
        self.web.bind.side_effect = OSError('busy')
        self.assertEqual(station.main(self.args), 1)
        self.http.assert_not_called()
        self.web.bind.side_effect = None
        for live in (dict(mqtt=dict(ready=False)), dict(source='simulation'), dict(dispatch_enabled=True),
                     dict(map_id='wrong'), dict(robots={'physical-2': {}})):
            self.response.read.return_value = json.dumps(dict(connected=True, ready=True, live=dict(self.live, **live)))
            self.assertEqual(station.main(self.args), 1)
        self.response.status = 301
        self.assertEqual(station.main(self.args), 1)
        self.serve.assert_not_called()
        self.viewer.assert_not_called()

    def test_viewer_is_opt_in_and_only_own_child_is_closed(self):
        with patch.object(station.uvicorn.Server, 'startup'), patch.object(station.pi_control, 'stop') as stop, \
                patch.dict(os.environ, AGV_TWIN_UNREAL_TOKEN='token'), ExitStack() as resources:
            server = station.StationServer(resources, viewer=True)
            server.started = True
            with self.assertRaises(StopIteration):
                server.startup().send(None)
            self.viewer.assert_called_once_with(8790, 'token', True)
            stop.assert_not_called()
        stop.assert_called_once_with(self.viewer.return_value)

    def test_interruption_closes_only_owned_socket_and_restores_environment(self):
        self.serve.side_effect = KeyboardInterrupt()
        self.assertEqual(station.main(self.args), 0)
        self.socket.return_value.__exit__.assert_called_once()
        self.assertEqual(os.environ['MQTT_HOST'], 'wrong')
        self.viewer.assert_not_called()
