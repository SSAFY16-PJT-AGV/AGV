"""Inert PEM-shaped text and temporary files only. No SSH, OpenSSL or PowerShell."""
import ast
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from field02 import transit_setup as setup


HOST = '192.168.17.3'
RELEASE = '910536f-12345678'
TICKET = 'ba'*16
STAMP = '2026-12-22T02:01:02.123456Z'
CSR = '-----BEGIN CERTIFICATE REQUEST-----\nTEST\n-----END CERTIFICATE REQUEST-----\n'
CERT = b'-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n'


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root/'.field/02'
        self.state.mkdir(parents=True)
        self.folder = self.state/('transit-'+TICKET)
        self.session = self.folder/'session'
        self.enterContext(patch.object(setup, 'ROOT', self.root))
        self.enterContext(patch.object(setup, 'STATE', self.state))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch.object(setup.uuid, 'uuid4', return_value=SimpleNamespace(hex=TICKET)))
        self.target = self.enterContext(patch.object(setup.probe, 'target', return_value='jet@192.168.17.4'))
        self.remote = self.enterContext(patch.object(setup.probe, 'remote', side_effect=self.fake_ssh))
        self.run = self.enterContext(patch.object(setup.subprocess, 'run', side_effect=self.fake_pwsh))
        (self.root/'.env.pi').write_text('PI_MQTT_PORT=1883\n')
        for name in ('.venv/mqtt-tools/mosquitto.exe', 'server/New-TransitSession.ps1',
                     'server/tools/charge_tls.py'):
            path = self.root/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# __BROKER_IP__ __BROKER_PORT__')
        self.release = dict(robot='physical-2', path=RELEASE, drive={'ok': True})
        (self.state/'release.json').write_text(json.dumps(self.release))
        (self.state/'calibration.json').write_text(json.dumps(
            dict(robot='physical-2', release=RELEASE, verified=True)))

    def fake_ssh(self, code, data=b''):
        ast.parse(code, feature_version=(3, 6))
        self.assertIn('physical-2', code)
        self.assertIn('SSH_CONNECTION', code)
        self.assertNotIn('motor', code)
        if not data:
            self.assertIn('mode=0o700', code)
            self.assertIn('/CN=receiver', code)
            self.assertNotIn("Path('receiver.key').read", code)
            return dict(csr=CSR, device_time=STAMP)
        self.assertIn('SSLContext', code)
        self.assertEqual(data, (self.session/'tls.zip').read_bytes())
        self.assertIn(setup.sha(data), code)
        return dict(staged=True, sha256=setup.sha(data))

    def fake_pwsh(self, args, **kwargs):
        if '-Command' in args:
            self.assertEqual(kwargs['env']['TRANSIT_PC'], HOST)
            self.assertIn('Find-NetRoute', args[-1])
            self.assertIn('GetActiveTcpListeners', args[-1])
            return SimpleNamespace(returncode=0)
        self.assertEqual(args[:3], ['pwsh.exe', '-NoProfile', '-NonInteractive'])
        self.assertIn('-TeamServe', args)
        for key, value in [('-Slot', '02'), ('-Port','28949'), ('-BrokerIP', HOST),
                           ('-EditorPort','8790'), ('-OutputDir',str(self.session)), ('-DeviceTime', STAMP)]:
            self.assertEqual(args[args.index(key)+1], value)
        self.assertEqual(Path(args[args.index('-ReceiverCsr')+1]).read_bytes(), CSR.encode())
        self.session.mkdir()
        cfg = dict(host=HOST, port=28949, editor_port=8790, robot_id='physical-2',
                   slot='02', session='1'*16)
        (self.session/'session.json').write_text(json.dumps(cfg))
        conf = ['listener 28949 '+HOST,'allow_anonymous false','persistence false','cafile ca.crt',
                'certfile broker.crt','keyfile broker.key','tls_version tlsv1.2',
                'require_certificate true','use_identity_as_username true','acl_file transit.acl']
        (self.session/'mosquitto.conf').write_text('\n'.join(conf))
        acl = []
        for role, read, write in [('server','read','write'), ('receiver','write','read')]:
            acl.append('user '+role)
            for access, topics in [(read, ('state','event','obs','conn')), (write, ('order','hold'))]:
                acl.extend('topic %s agv/physical-2/%s' % (access, topic) for topic in topics)
        (self.session/'transit.acl').write_text('\n'.join(acl))
        with zipfile.ZipFile(self.session/'tls.zip', 'x') as archive:
            for name in setup.PUBLIC:
                raw = ('# '+HOST+' 28949\n').encode() if name=='relay.py' else CERT
                (self.session/name).write_bytes(raw)
                archive.writestr(name,raw)

    def test_init_and_independent_stage_only_transfer_public_bundle(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup.main(['--init', '--broker-ip', HOST]), 0)
            self.assertIn(TICKET, out.getvalue())
            self.assertEqual(self.remote.call_count, 1)
            self.assertFalse((self.folder/'staged.json').exists())
            self.assertEqual(setup.main(['--stage', TICKET]), 0)
        self.assertNotIn('BEGIN CERTIFICATE', out.getvalue())
        self.assertNotIn('jet@', out.getvalue())
        self.assertEqual(self.remote.call_count, 2)
        self.assertEqual(self.run.call_count, 3)
        self.assertTrue((self.folder/'staged.json').is_file())
        self.assertRaises(ValueError, setup.stage, TICKET)
        self.assertRaises(FileExistsError, setup.init, HOST)
        self.assertEqual(self.remote.call_count, 2)

    def test_rejects_wrong_ip_busy_port_or_changed_release_before_ssh(self):
        for ip in ('0.0.0.0', '127.0.0.1', '192.168.17.4', 'bad', '::1'):
            with self.assertRaises(ValueError):
                setup.init(ip)
        self.run.side_effect = None
        self.run.return_value = SimpleNamespace(returncode=4)
        self.assertRaises(ValueError, setup.init, HOST)
        (self.state/'release.json').write_text(json.dumps(dict(self.release, robot='physical-1')))
        self.assertRaises(ValueError, setup.init, HOST)
        self.remote.assert_not_called()
        self.assertFalse(self.folder.exists())

    def test_incorrect_csr_does_not_reach_session_generator(self):
        self.remote.side_effect = None
        self.remote.return_value = dict(csr=CSR+'private data', device_time=STAMP)
        self.assertRaises(ValueError, setup.init, HOST)
        self.assertEqual(self.run.call_count, 1)
        self.assertFalse((self.folder/'receiver.csr').exists())

    def test_stage_rejects_path_target_changed_hash_and_extra_members(self):
        setup.init(HOST)
        for value in ('../'+TICKET, TICKET.upper(), 'x'):
            self.assertRaises(ValueError, setup.stage, value)
        self.target.return_value = 'jet@192.168.17.8'
        self.assertRaises(ValueError, setup.stage, TICKET)
        self.target.return_value = 'jet@192.168.17.4'
        with zipfile.ZipFile(self.session/'tls.zip', 'a') as archive:
            archive.comment = b'changed'
        self.assertRaises(ValueError, setup.stage, TICKET)
        with zipfile.ZipFile(self.session/'tls.zip', 'a') as archive:
            archive.writestr('../server.key', b'forbidden')
        self.assertRaises(ValueError, setup.stage, TICKET)
        self.assertEqual(self.remote.call_count, 1)

    def test_no_success_receipt_for_wrong_receiver_digest(self):
        setup.init(HOST)
        self.remote.side_effect = None
        self.remote.return_value = dict(staged=True, sha256='0'*64)
        self.assertRaises(ValueError, setup.stage, TICKET)
        self.assertFalse((self.folder/'staged.json').exists())


if __name__ == '__main__':
    unittest.main()
