"""Offline checks for receiver diagnostics and the Python 3.6 SSH payload."""
import ast
import base64
import io
import json
from pathlib import Path
import shlex
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

from field02 import paired_relay, renew_pair, station_receiver as receiver, web_bridge


class TunnelDiagnostics(unittest.TestCase):
    def setUp(self):
        for name in ('socket.socket', 'subprocess.Popen', 'ssl.create_default_context'):
            self.enterContext(patch(name, side_effect=AssertionError('offline only')))
        self.bridge = web_bridge.WebBridge.__new__(web_bridge.WebBridge)
        self.bridge.log = Mock()
        self.bridge.trial = 'a' * 32
        self.bridge.state = 'connecting'
        self.bridge.mapped = False

    def test_clock_is_utc_not_browser_local_time(self):
        self.bridge._line('FIELD_CLOCK 1700000000')
        self.bridge.log.assert_called_once_with('clock', 'Jetson UTC 2023-11-14T22:13:20')
        self.assertEqual(self.bridge.state, 'connecting')

    def test_malformed_clock_is_ignored(self):
        for stamp in ('', 'yesterday', '170000000', '17000000000', '170000000X', '170000000²',
                      '1700000000 trailing'):
            self.bridge._line('FIELD_CLOCK ' + stamp)
        self.bridge.log.assert_not_called()

    def test_tunnel_error_is_bounded_and_does_not_change_state(self):
        self.bridge._line('FIELD_TUNNEL SSLError <bad>\t' + 'x' * 150 + 'END')
        self.bridge.log.assert_called_once()
        kind, message = self.bridge.log.call_args.args
        self.assertEqual(kind, 'tunnel')
        self.assertIn('SSLError bad', message)
        self.assertNotRegex(message, r'[<>\t]|END')
        self.assertLessEqual(len(message.split(' · ')[-1]), 80)
        self.assertEqual(self.bridge.state, 'connecting')

    def test_failed_tls_handshake_closes_stream_and_logs_only_error_type_and_reason(self):
        writer = Mock()
        err = ssl.SSLError('private details')
        err.reason = 'CERTIFICATE_VERIFY_FAILED'
        with patch.object(paired_relay, 'tunnel_open', Mock(return_value=object())), \
                patch.object(paired_relay.asyncio, 'wait_for', side_effect=err), \
                patch('sys.stderr', new_callable=io.StringIO) as stderr:
            task = paired_relay._tunnel_pair(None, '192.0.2.2', None, writer)
            with self.assertRaises(StopIteration):
                task.send(None)
        writer.close.assert_called_once()
        line = stderr.getvalue().strip()
        self.assertEqual(line, 'FIELD_TUNNEL SSLError CERTIFICATE_VERIFY_FAILED')
        self.bridge._line(line)
        self.bridge.log.assert_called_once_with('tunnel', 'SSH 터널 진단 · SSLError CERTIFICATE_VERIFY_FAILED')

    def test_web_bootstrap_splits_helper_before_receiver_subscriptions(self):
        # Build only. Do not open a real station, credentials, or execute the payload.
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        ticket, target, host = 'b' * 32, 'jetbot@192.0.2.2', '192.0.2.1'
        session = root / 'session'
        session.mkdir()
        cfg = dict(host=host, port=28949, slot='02', robot_id='physical-2', session='1' * 16)
        (session / 'session.json').write_text(json.dumps(cfg))
        (root / 'setup.json').write_text(json.dumps(dict(
            ticket=ticket, target_sha=receiver.sha(target.encode()), broker=host,
            archive_sha=receiver.sha(b'tls.zip'))))
        for name in ('tls.zip', 'ca.crt', 'receiver.crt', 'relay.py'):
            (session / name).write_bytes(name.encode())
        active = root / ('station-' + '2' * 16)
        active.mkdir()
        (active / 'session.json').write_text(json.dumps(dict(cfg, session='2' * 16)))
        sources = ('agv/nav/navigator.py', 'agv/link/controller.py', 'agv/runner.py', 'agv/turn_profile.py')
        record = dict(folder='station-12345678', motion=False, archive='3' * 64, ack=[1, 1],
                      proof='ffc59b8a553db26f1d3fa7d067f8a16ad2f62557bd9dc7d95a3bbb0947138e90',
                      sources={str(Path(p)): receiver.sha((receiver.probe.ROOT / p).read_bytes()) for p in sources})
        with patch.object(receiver, '_directory', return_value=root), \
                patch.object(receiver, 'active_folder', return_value=active), \
                patch.object(receiver.probe, 'target', return_value=target), \
                patch.object(renew_pair, 'receipt', return_value=record):
            args = receiver.command(ticket, self.bridge.trial, west=True, paired=True, web=True)
        self.assertLess(len(args[-1]), 30000)
        bootstrap = shlex.split(args[-1])[-1]
        payload, = [n.value for n in ast.walk(ast.parse(bootstrap))
                    if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 100]
        program = zlib.decompress(base64.b85decode(payload)).decode()
        module = ast.parse(program, feature_version=(3, 6))
        helper, = [node.value.value for node in module.body if isinstance(node, ast.Assign)
                   and getattr(node.targets[0], 'id', '') == 'TUNNEL_SOURCE']
        init = ast.parse("exec(TUNNEL_SOURCE.rsplit('\\ntunnel_main(',1)[0])").body[0]
        self.assertIn(ast.dump(init), [ast.dump(node) for node in module.body if isinstance(node, ast.Expr)])
        prefix, invocation = helper.rsplit('\ntunnel_main(', 1)
        self.assertEqual(invocation.strip(), 'sys.argv[1])')
        child = ast.parse(prefix, feature_version=(3, 6))
        self.assertIn('tunnel_main', [getattr(n, 'name', None) for n in child.body])
        self.assertNotIn('verify_mqtt_subscriptions', helper)
        self.assertIn('FIELD_TUNNEL', helper)
        self.assertIn('FIELD_CLOCK', program)
        definitions = [getattr(n, 'name', None) for n in module.body]
        self.assertNotIn('tunnel_main', definitions)
        self.assertEqual(definitions.count('verify_mqtt_subscriptions'), 1)
        self.assertEqual(definitions.count('paired_relay'), 1)
        self.assertEqual(definitions.count('web_orders'), 1)
        self.assertEqual(definitions.count('next_request'), 1)
