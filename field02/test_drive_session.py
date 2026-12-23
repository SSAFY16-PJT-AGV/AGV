"""Offline menu, launch and browser handoff tests with inert pairing records."""
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

from field02 import drive_session as drive, offline_report, renew_pair, transit_setup
from field02 import transit_station as station
from field02.web_bridge import WebBridge
from server.field_console import FieldConsole
from server.tools import field_session as menu


TICKET = 'a' * 32
BROKER = '192.0.2.1'
TARGET = 'offline@192.0.2.2'
WEB_TOKEN = 'browser-test-only_' * 3
UE_TOKEN = 'unreal-test-only_' * 3
AUTH = {'SSH_AUTH_SOCK': 'test-only-agent-location'}


class DriveSessionTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'AGV_TWIN_UNREAL_TOKEN': UE_TOKEN}, clear=True))
        self.out, self.err = io.StringIO(), io.StringIO()
        self.out.isatty = lambda: True
        self.enterContext(patch.object(sys, 'stdout', self.out))
        self.enterContext(patch.object(sys, 'stderr', self.err))
        self.enterContext(patch.object(sys, 'stdin', NS(isatty=lambda: True)))
        for target in ('socket.socket', 'socket.getaddrinfo', 'sqlite3.connect', 'subprocess.Popen',
                       'threading.Thread.start', 'cv2.VideoCapture', 'uvicorn.Server.run',
                       'server.tools.field_session.viewer', 'server.tools.field_session.live',
                       'field02.probe.remote'):
            self.enterContext(patch(target, side_effect=AssertionError('offline only: ' + target)))
        self.enterContext(patch.object(transit_setup, 'STATE', self.state))
        self.enterContext(patch.object(drive.probe, 'STATE', self.state))
        self.enterContext(patch.object(drive.probe, 'target', return_value=TARGET))
        self.enterContext(patch.object(drive, 'time', NS(time=lambda: 1700000000)))
        self.cert = dict(notBefore='Nov 14 22:13:20 2023 GMT', notAfter='Nov 14 22:18:20 2023 GMT')
        self.enterContext(patch.object(drive.ssl._ssl, '_test_decode_cert', return_value=self.cert))
        self.preflight = self.enterContext(patch.object(drive, '_preflight'))
        self.observer = self.enterContext(patch.object(station, 'check_observer'))
        self.pi = self.enterContext(patch.object(drive.pi_control, 'run'))
        self.provision = self.enterContext(patch.object(drive.west_station, 'provision',
                                                        return_value=self.state / 'new-station'))
        self.run = self.enterContext(patch.object(station, 'run'))
        self.bridge = self.enterContext(patch.object(drive, 'WebBridge'))
        self.unlock = self.enterContext(patch.object(drive.session_ssh, 'unlocked'))
        self.unlock.return_value.__enter__.return_value = (AUTH, object())
        self.batch = self.enterContext(patch.object(drive.session_ssh, 'batch'))
        self.browser = self.enterContext(patch.object(station.webbrowser, 'open', return_value=True))
        self.token = self.enterContext(patch.object(station.secrets, 'token_urlsafe', return_value=WEB_TOKEN))
        self.root = self.pair(TICKET)

    def tearDown(self):
        output = self.out.getvalue() + self.err.getvalue()
        for secret in (TICKET, WEB_TOKEN, UE_TOKEN, AUTH['SSH_AUTH_SOCK'], '#field-session='):
            self.assertNotIn(secret, output)

    def pair(self, ticket):
        root = self.state / ('transit-' + ticket)
        session = root / 'session'
        session.mkdir(parents=True)
        (session / 'tls.zip').write_bytes(b'inert-test-archive')
        cfg = dict(slot='02', robot_id='physical-2', host=BROKER, port=28949,
                   editor_port=8790, session='c' * 16)
        meta = dict(ticket=ticket, broker=BROKER, target_sha=drive.sha(TARGET.encode()),
                    archive_sha=drive.sha(b'inert-test-archive'))
        rec = dict(ack=[1, 1], motion=False, proof=renew_pair.REFERENCE,
                   archive='e' * 64, folder='station-aaaaaaaa')
        for path, data in ((session / 'session.json', cfg), (root / 'setup.json', meta),
                           (root / renew_pair.VERIFIED, rec)):
            path.write_text(json.dumps(data), encoding='ascii')
        return root

    def test_password_start_reuses_observer_with_fresh_station_and_no_key(self):
        drive.start()
        self.preflight.assert_called_once_with(BROKER)
        self.observer.assert_called_once_with()
        self.pi.assert_not_called()
        self.unlock.assert_not_called()
        self.provision.assert_called_once_with(TICKET, select=True)
        self.bridge.assert_called_once_with(TICKET, self.provision.return_value, auth=None)
        self.run.assert_called_once_with(self.provision.return_value, viewer=True, bridge=self.bridge.return_value)
        self.bridge.return_value.prepare.assert_not_called()

    def test_key_start_shares_agent_only_until_observer_callback_finishes(self):
        def ready(**opts):
            self.provision.assert_not_called()
            self.assertTrue(opts['live'] and opts['return_after_ready'])
            self.assertEqual(opts['risk_slot'], '02')
            self.assertIs(opts['ssh_env'], AUTH)
            self.assertIs(opts['ssh_builder'](['ssh']), self.batch.return_value)
            self.batch.assert_called_once_with(['ssh'], AUTH)
            opts['on_ready']()
            self.unlock.return_value.__exit__.assert_not_called()

        self.observer.side_effect = ConnectionRefusedError()
        self.pi.side_effect = ready
        drive.start(use_key=True)
        self.pi.assert_called_once()
        self.bridge.assert_called_once_with(TICKET, self.provision.return_value, auth=AUTH)
        self.unlock.return_value.__exit__.assert_called_once()
        self.run.assert_called_once()

    def test_unavailable_observer_does_not_create_station_before_ready(self):
        self.observer.side_effect = OSError()
        drive.launch(TICKET)
        opts = self.pi.call_args.kwargs
        self.assertIsNone(opts['ssh_env'])
        self.assertIsNone(opts['ssh_builder'])
        self.provision.assert_not_called()
        self.run.assert_not_called()

    def test_unsafe_observer_or_failed_station_is_never_retried(self):
        self.observer.side_effect = RuntimeError('invalid observer')
        self.assertRaises(RuntimeError, drive.launch, TICKET)
        self.provision.assert_not_called()
        self.observer.side_effect = None
        self.run.side_effect = OSError('station refused')
        self.assertRaises(OSError, drive.start, use_key=True)
        self.unlock.return_value.__exit__.assert_called_once()
        self.provision.assert_called_once()
        self.run.assert_called_once()
        self.pi.assert_not_called()

    def test_interactive_terminal_and_active_stop_checked_before_unlock(self):
        for stream in (sys.stdin, sys.stdout):
            with patch.object(stream, 'isatty', return_value=False):
                self.assertRaises(ValueError, drive.start, use_key=True)
        sid = 'b' * 16
        folder = self.root / ('station-' + sid)
        folder.mkdir()
        for path in (self.root / 'active-station.json', folder / 'session.json'):
            path.write_text(json.dumps(dict(session=sid)))
        (folder / 'STOP').touch()
        self.assertRaises(ValueError, drive.start, use_key=True)
        self.preflight.assert_not_called()
        self.unlock.assert_not_called()
        self.observer.assert_not_called()

    def test_preflight_failure_cannot_unlock_or_provision(self):
        self.preflight.side_effect = ValueError('preflight refused')
        self.assertRaises(ValueError, drive.start, use_key=True)
        self.unlock.assert_not_called()
        self.observer.assert_not_called()
        self.provision.assert_not_called()
        self.run.assert_not_called()

    def test_reject_ambiguous_expiring_modified_or_unverified_pair(self):
        self.cert['notAfter'] = 'Nov 14 22:16:20 2023 GMT'  # exactly 180 seconds remaining
        self.assertRaises(ValueError, drive.start)
        self.cert['notAfter'] = 'Nov 14 22:18:20 2023 GMT'
        other = self.pair('b' * 32)
        self.assertRaises(ValueError, drive.start)
        (other / 'session/tls.zip').write_bytes(b'changed')
        self.assertEqual(drive.pairing(self.state)[0], TICKET)
        (self.root / renew_pair.VERIFIED).write_text('{"ack":[0,0]}')
        self.assertRaises(ValueError, drive.start)
        self.preflight.assert_not_called()
        self.provision.assert_not_called()

    def test_menu_drives_only_the_selected_branch(self):
        calls = Mock()
        with patch.object(drive, 'start', calls.start), patch('field02.transfer_session.start', calls.fleet), \
                patch.object(renew_pair, 'renew', calls.renew), \
                patch.object(menu.session_ssh, 'setup', calls.setup), patch.object(offline_report, 'main', calls.verify), \
                patch.object(sys, 'argv', ['menu']), patch('builtins.input', side_effect=[
                    '02', '01', '02L', '02D', ' 02r ', '02k', '02DK', '02S', '02t', '0']):
            self.assertEqual(menu.main(), 0)
        self.assertEqual(calls.mock_calls, [call.fleet(use_key=False), call.fleet(use_key=False), call.fleet(use_key=False),
                                           call.start(use_key=False), call.renew(), call.fleet(use_key=True),
                                           call.start(use_key=True), call.setup(slot='02'), call.verify()])
        self.assertIn('02T', self.out.getvalue())
        self.provision.assert_not_called()
        self.browser.assert_not_called()

    def test_attended_menu_does_not_echo_os_errors_or_private_arguments(self):
        for number in ('02', '02K', '02R', '02S'):
            mode = menu.MODES[number][0]
            for failure in (OSError(AUTH['SSH_AUTH_SOCK']), KeyError(TICKET),
                            subprocess.CalledProcessError(1, ['test-only', UE_TOKEN]),
                            RuntimeError('browser refused #field-session=' + WEB_TOKEN),
                            ValueError('untrusted output ' + TICKET * 8)):
                with self.subTest(number=number, error=type(failure).__name__), \
                        patch.object(sys, 'argv', ['menu', mode]), \
                        patch.object(menu, 'execute', side_effect=failure) as execute:
                    offset = self.err.tell()
                    self.assertEqual(menu.main(), 1)
                    execute.assert_called_once_with(mode)
                    self.assertIn('실행 중단', self.err.getvalue()[offset:])
        # tearDown checks both streams for all above test secrets.

    def console(self, resources, viewer=True):
        # Exercise the real handler without initializing uvicorn or its logging.
        server = station.StationServer.__new__(station.StationServer)
        server.resources, server.viewer, server.bridge = resources, viewer, Mock()
        app = NS(state=NS(field_station=Mock(), live_runtime=NS(operation_logs=Mock()),
                          mqtt_service=Mock(), twin_peers=set()))
        return server, app

    def test_console_secret_in_fragment_only_and_live_viewer_gate_and_cleanup(self):
        with ExitStack() as resources:
            server, app = self.console(resources)
            state = app.state
            server.open_console(app)
            self.assertIsInstance(state.field_console, FieldConsole)
            self.assertIs(state.field_console.bridge, server.bridge)
            self.token.assert_called_once_with(32)
            self.browser.assert_called_once_with('http://127.0.0.1:8790/control/#field-session=' + WEB_TOKEN)
            self.assertNotIn(WEB_TOKEN, str(server.bridge.mock_calls))
            self.assertNotIn(WEB_TOKEN, os.environ.values())
            self.assertEqual(server.bridge.method_calls, [call.bind_log(state.live_runtime.operation_logs),
                                                          call.start(state.field_station)])
            server.bridge.prepare.assert_not_called()
            state.field_station.submit.assert_not_called()
            for peer, connected, ready in ((False, True, True), (True, False, True),
                                           (True, True, False), (True, True, True)):
                state.twin_peers = {1} if peer else set()
                state.mqtt_service.snapshot.return_value = dict(connected=connected, ready=ready)
                self.assertEqual(state.field_console.viewer_ready(), peer and connected and ready)
            server.bridge.close.assert_not_called()
        server.bridge.close.assert_called_once()
        self.assertIsNone(state.field_console)

    def test_console_binds_only_own_live_journal_before_start(self):
        # Path validation uses empty placeholders. No database is opened.
        folder = self.root / 'session'
        journal = folder / 'station-02' / 'routes.sqlite3'
        journal.parent.mkdir()
        journal.touch()
        other = self.root / 'routes.sqlite3'
        other.touch()
        for source, path in (('simulation', journal), ('live', other), ('live', journal)):
            with self.subTest(source=source, path=path), ExitStack() as resources:
                server, app = self.console(resources)
                server.bridge = WebBridge(TICKET, folder)
                start = resources.enter_context(patch.object(server.bridge, 'start'))
                record = NS(source=source, path=path)
                app.state.live_runtime.operation_logs = record
                if source != 'live' or path != journal:
                    self.assertRaises(ValueError, server.open_console, app)
                    start.assert_not_called()
                    self.browser.assert_not_called()
                else:
                    server.open_console(app)
                    self.assertIs(server.bridge.twin_log, record)
                    start.assert_called_once_with(app.state.field_station)
                    self.browser.assert_called_once()
            self.assertIsNone(app.state.field_console)
            self.assertTrue(server.bridge.closed.is_set())
        self.assertEqual(journal.read_bytes(), b'')

    def test_browser_errors_never_print_the_session_or_trigger_a_retry(self):
        self.browser.side_effect = OSError('refused #field-session=' + WEB_TOKEN)
        with ExitStack() as resources:
            server, app = self.console(resources)
            server.open_console(app)
            self.assertIn('브라우저', self.out.getvalue())
            self.browser.assert_called_once()
            server.bridge.prepare.assert_not_called()
        server.bridge.close.assert_called_once()
        self.assertIsNone(app.state.field_console)

    def test_absent_station_or_disabled_viewer_never_opens_console(self):
        for viewer in (False, True):
            with ExitStack() as resources:
                server, app = self.console(resources, viewer)
                if viewer:
                    app.state.field_station = None
                self.assertRaises(RuntimeError, server.open_console, app)
                server.bridge.start.assert_not_called()
        self.token.assert_not_called()
        self.browser.assert_not_called()

    def test_receiver_start_failure_clears_console_without_browser_handoff(self):
        with self.assertRaises(RuntimeError), ExitStack() as resources:
            server, app = self.console(resources)
            server.bridge.start.side_effect = RuntimeError('unavailable')
            server.open_console(app)
        self.browser.assert_not_called()
        server.bridge.close.assert_called_once()
        self.assertIsNone(app.state.field_console)


if __name__ == '__main__':
    unittest.main()
