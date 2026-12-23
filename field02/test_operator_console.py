"""Offline command console with an in-memory receiver and temporary station files."""
import io
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from agv import robotcfg
from agv.link import FakeLink, LinkController
from agv.nav import Navigator
from agv.nav.navigator import ConfirmedWestStart
from agv.runner import ExploreRunner
from field02 import operator_console as console
from server.charge_trip import RAW
from server.field_station import FieldStation


TICKET = 'a' * 32
PREVIOUS = 'b' * 16
SESSION = 'c' * 16
INERT_KEY = 'd' * 64


class OperatorConsoleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(console, 'ROOT', self.root))
        self.http = self.enterContext(patch.object(console, 'HTTPConnection'))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('offline tests only')))
        self.clock = SimpleNamespace(monotonic=lambda: 12., time=lambda: 1000.)
        for module in ('field02.operator_console', 'server.empty_trip', 'server.field_station',
                       'agv.nav.navigator'):
            self.enterContext(patch(module + '.time', self.clock))
        self.output = self.enterContext(patch('sys.stdout', io.StringIO()))
        self.tty = self.enterContext(patch.object(console, '_tty', return_value=True))
        self.parent = self.root / ('transit-' + TICKET)
        self.folder = self.parent / 'session'
        self.folder.mkdir(parents=True)
        self.config = dict(session=PREVIOUS, slot='02', robot_id='physical-2',
                           port=28949, editor_port=8790)
        (self.folder / 'session.json').write_text(json.dumps(self.config))
        (self.folder / 'local.key').write_text(INERT_KEY)
        (self.folder / 'submitted.json').write_text('{}')
        self.station = FieldStation(self.folder, PREVIOUS, choose=True, slot='02')
        self.station.link = True
        self.station.watchers[1] = self.clock.monotonic()
        self.station.client = Mock()
        self.station.client.publish.return_value = SimpleNamespace(rc=0)
        with patch('server.field_station.secrets.token_hex', return_value=SESSION):
            self.station.submit('초기화')
        self.journal = self.folder / SESSION
        self.reset = self.parent / 'west-session.json'
        self.reset.write_text(json.dumps(dict(session=SESSION, previous=PREVIOUS)))
        self.station.receive('conn', 'online', self.clock.monotonic())
        proof = ConfirmedWestStart('physical-2', 'N06', 'E6', uuid.uuid4().hex, 'e' * 64,
                                   True, True, True, self.clock.monotonic())
        nav = Navigator.from_confirmed_start(self.station.m.map, proof)
        link = FakeLink('physical-2')
        link.hold_ready = True
        link.publish_observation = Mock(return_value=True)
        runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                               explorer=nav, robot_id='physical-2')
        ctl = LinkController(link, nav, RAW, start_node='N06')
        ctl.attach(runner)
        self.station.receive('state', ctl.state(123.), self.clock.monotonic())
        self.snapshot = self.station.status_snapshot()
        self.commands = []
        self.get = lambda: self.snapshot
        self.post = self.station.submit
        self.http.return_value.getresponse.side_effect = self.respond

    def respond(self):
        conn = self.http.return_value
        method, path = conn.request.call_args.args
        self.assertEqual(self.http.call_args.args, ('127.0.0.1', 8790))
        if method == 'GET':
            self.assertEqual(path, '/status')
            self.assertFalse(conn.request.call_args.kwargs)
            result = self.get()
        else:
            self.assertEqual((method, path), ('POST', '/command'))
            sent = conn.request.call_args.kwargs
            data = json.loads(sent['body'].decode('utf8'))
            self.assertEqual(set(data), {'command'})
            command = data['command']
            self.commands.append(command)
            headers = {'Content-Type': 'application/json'}
            if command == '정지':
                result = {'phase': 'HOLDING'}
            else:
                self.assertEqual(command, '이동 N03')
                headers['X-Transit-Key'] = INERT_KEY
                result = self.post(command)
            self.assertEqual(sent['headers'], headers)
        return SimpleNamespace(status=200, read=lambda n: json.dumps(result).encode())

    def run_console(self, *answers, args=()):
        with patch('builtins.input', side_effect=list(answers) + ['종료']):
            self.assertEqual(console.main(args), 0)
        for private in (INERT_KEY, TICKET, PREVIOUS, SESSION, self.snapshot['last']['robot_session']):
            self.assertNotIn(private, self.output.getvalue())

    def test_reset_journal_real_team_status_and_single_move(self):
        self.run_console('상태', '이동 N03', '현장 확인', '이동 N03', '현장 확인')
        self.assertEqual(self.commands, ['이동 N03'])
        self.assertEqual(self.station.client.publish.call_count, 1)
        self.assertTrue((self.journal / console.MARK).is_file())
        self.assertEqual(json.loads((self.journal / 'submitted.json').read_bytes())['order_id'],
                         SESSION + '-transit')
        self.assertIn('주문을 접수', self.output.getvalue())

    def test_without_reset_uses_original_journal(self):
        with tempfile.TemporaryDirectory() as other:
            parent = Path(other).resolve() / ('transit-' + TICKET)
            folder = parent / 'session'
            folder.mkdir(parents=True)
            for name in ('session.json', 'local.key'):
                shutil.copyfile(self.folder / name, folder / name)
            shutil.copyfile(self.journal / 'arrivals.jsonl', folder / 'arrivals.jsonl')
            with patch.object(console, 'ROOT', parent.parent):
                self.assertEqual(console.readiness(self.snapshot)[0][:3], (folder, folder, PREVIOUS))

    def test_only_one_matching_session_or_explicit_ticket(self):
        shutil.copytree(self.parent, self.root / ('transit-' + 'f' * 32))
        self.run_console('이동 N03', '현장 확인')
        self.assertFalse(self.commands)
        self.run_console('이동 N03', '현장 확인', args=[TICKET])
        self.assertEqual(self.commands, ['이동 N03'])

    def test_unattended_other_destinations_and_missing_confirmation_blocked(self):
        self.tty.return_value = False
        self.run_console('이동 N03', '현장 확인')
        self.tty.return_value = True
        self.run_console('이동 N02', '이동', '초기화', '이동 N03 ', '이동 N03', '취소')
        self.assertFalse(self.commands)
        self.assertFalse((self.journal / console.MARK).exists())
        self.assertEqual(console.main(['..']), 2)

    def test_recheck_after_confirmation(self):
        updated = dict(self.snapshot, captured_at=999.49)
        self.get = Mock(side_effect=[self.snapshot, self.snapshot, updated])
        self.run_console('이동 N03', '현장 확인')
        self.assertFalse(self.commands)

    def test_stale_wrong_heading_and_unready_rejected(self):
        state = self.snapshot
        for change in (dict(phase='PARKED'), dict(broker=False), dict(editor=False),
                       dict(sent=True), dict(captured_at=999.50), dict(captured_at=1001.),
                       dict(robot=dict(state['robot'], age=.5)),
                       dict(robot=dict(state['robot'], id='AGV_01')),
                       dict(last_confirmed={'node': 'N06', 'entry': 'E7~r'}),
                       dict(last=dict(state['last'], pose=dict(x=1493., y=868., th=-.6, src='node'))),
                       dict(last=dict(state['last'], hold_ready=False)),
                       dict(last=dict(state['last'], obs_id=False)),
                       dict(last=dict(state['last'], task='pick'))):
            with self.subTest(change=change):
                self.get = lambda: dict(state, **change)
                self.run_console('이동 N03', '현장 확인')
                self.assertFalse(self.commands)

    def test_wrong_session_journal_or_emergency_flag(self):
        self.reset.write_text(json.dumps(dict(session=SESSION, previous='f' * 16)))
        self.run_console('이동 N03', '현장 확인')
        self.reset.write_text(json.dumps(dict(session=SESSION, previous=PREVIOUS)))
        (self.folder / 'STOP').touch()
        self.run_console('이동 N03', '현장 확인', '정지')
        self.assertEqual(self.commands, ['정지'])

    def test_timeout_no_retry_or_exception_leak_even_after_reopen(self):
        self.post = Mock(side_effect=TimeoutError(INERT_KEY))
        self.run_console('이동 N03', '현장 확인')
        self.run_console('이동 N03', '현장 확인', '정지')
        self.assertEqual(self.commands, ['이동 N03', '정지'])
        self.assertIn('불확실', self.output.getvalue())

    def test_stop_at_confirmation_and_stop_without_key_or_fresh_status(self):
        self.run_console('이동 N03', '정지')
        self.snapshot.update(phase='HOLDING', sent=True, captured_at=990.)
        self.run_console('정지')
        self.assertEqual(self.commands, ['정지', '정지'])

    def test_redirect_does_not_forward_credentials(self):
        self.http.return_value.getresponse.side_effect = None
        self.http.return_value.getresponse.return_value.status = 307
        self.run_console('이동 N03', '현장 확인')
        self.assertTrue(all(c.args == ('GET', '/status') for c in self.http.return_value.request.call_args_list))


if __name__ == '__main__':
    unittest.main()
