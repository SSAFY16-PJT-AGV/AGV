"""Verified journal rollover with synthetic state reports and an offline publisher."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from field02 import operator_console as operator
from field02.station_receiver import west_session
from server.field_station import FieldStation


class NextMissionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no process')))
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(operator, 'ROOT', base))
        self.ticket = 'a' * 32
        self.initial = 'a' * 16
        root = base / ('transit-' + self.ticket)
        self.folder = root / ('station-' + self.initial)
        self.folder.mkdir(parents=True)
        (root / 'active-station.json').write_text(json.dumps(dict(session=self.initial)))
        self.pointer = self.folder / 'west-session.json'
        cfg = dict(slot='02', robot_id='physical-2', editor_port=8790, port=28949, session=self.initial)
        (self.folder / 'session.json').write_text(json.dumps(cfg))
        (self.folder / 'local.key').write_text('b' * 64)
        self.s = s = FieldStation(self.folder, self.initial, choose=True, slot='02')
        s.config = cfg
        s.client = Mock()
        s.client.publish.return_value.rc = 0
        s.link = True

    def idle(self, device):
        s = self.s
        now = time.monotonic()
        s.watchers[1] = now
        if not s.m.online:
            s.receive('conn', 'online', now)
        row = dict(robot_id='physical-2', robot_session=device, status='IDLE', last_node='N06',
                   dir='fwd', map_id=operator.MAP, ts=now, hold_ready=True, obs_id=0, edge=None,
                   next_node=None, progress=None, order_id=None, seq=None, released_until=None,
                   error=None, rejected=None, task=None, carrying=None,
                   pose=dict(x=1493., y=868., th=-178.9, src='node'))
        s.receive('state', row, now)

    def release(self, device):
        self.idle(device)
        match, reason = operator.readiness(self.s.status_snapshot(), self.ticket)
        self.assertEqual(match, (self.folder, self.s.order_folder, self.s.m.session, device), reason)
        (self.s.order_folder / operator.MARK).touch(exist_ok=False)
        return self.s.submit('이동 N03')

    def offline(self):
        self.s.receive('conn', 'offline', time.monotonic())

    def rotate(self, *, confirmed=True, stop_commanded=True):
        return self.s.next_mission(self.s.m.session, confirmed=confirmed, stop_commanded=stop_commanded)

    def test_two_orders_preserve_journals_and_require_new_position(self):
        s = self.s
        first = self.release('1' * 16)
        self.offline()
        self.assertEqual(s.m.phase, 'RECOVERY')
        new = self.rotate()
        self.assertNotEqual(new, self.initial)
        self.assertEqual(json.loads(self.pointer.read_bytes()), dict(previous=self.initial, session=new))
        self.assertEqual(s.order_folder, self.folder / new)
        hardware_profile = dict(s.config, session='f' * 16)
        self.assertEqual(west_session(self.folder.parent, hardware_profile, web=True), new)
        self.assertEqual(s.folder, self.folder)
        self.assertEqual(s.config['session'], self.initial)
        self.assertEqual((s.m.phase, s.m.sent, s.m.last, s.m.order), ('WAIT', False, None, None))
        self.assertEqual(s.m.targets, [])
        self.assertIsNone(s.started)
        self.assertTrue(s.link and s.running)
        self.assertFalse(s.shutdown_requested.is_set())
        self.idle('1' * 16)
        self.assertIsNone(s.m.device)
        with self.assertRaises(ValueError):
            s.submit('이동 N03')
        self.assertEqual(s.client.publish.call_count, 1)
        second = self.release('2' * 16)
        self.assertEqual(second['order_id'], new + '-transit')
        with self.assertRaises(ValueError):
            west_session(self.folder.parent, hardware_profile, web=True)
        self.assertEqual(json.loads((self.folder / 'submitted.json').read_bytes()), first)
        self.assertEqual(json.loads((s.order_folder / 'submitted.json').read_bytes()), second)
        self.assertTrue((self.folder / operator.MARK).exists())
        self.assertTrue((s.order_folder / operator.MARK).exists())
        self.offline()
        with self.assertRaises(ValueError):
            s.next_mission(self.initial, confirmed=True, stop_commanded=True)
        third = self.rotate()
        self.assertEqual(json.loads(self.pointer.read_bytes()), dict(previous=self.initial, session=third))
        self.assertEqual(west_session(self.folder.parent, hardware_profile, web=True), third)
        self.assertEqual(s.retired, {'1' * 16, '2' * 16})
        self.assertEqual(s.client.publish.call_count, 2)

    def test_unconfirmed_or_active_mission_cannot_roll_over(self):
        s = self.s
        with self.assertRaises(ValueError):
            self.rotate()
        self.release('1' * 16)
        with self.assertRaises(ValueError):
            self.rotate()
        self.offline()
        for field in ('confirmed', 'stop_commanded'):
            for value in (False, None, 1):
                with self.assertRaises(ValueError):
                    self.rotate(**{field: value})
        for phase in ('HOLDING', 'STOP', 'TO_N03', 'READY', 'WAIT'):
            with patch.object(s.m, 'phase', phase), self.assertRaises(ValueError):
                self.rotate()
        for key in ('link', 'running', 'choose'):
            with patch.object(s, key, False), self.assertRaises(ValueError):
                self.rotate()
        with patch.object(s.m, 'online', True), self.assertRaises(ValueError):
            self.rotate()
        (self.folder / 'STOP').touch()
        with self.assertRaises(ValueError):
            self.rotate()
        self.assertFalse(self.pointer.exists())
        self.assertEqual(s.client.publish.call_count, 1)

    def test_journal_failure_does_not_consume_mission(self):
        self.release('1' * 16)
        self.offline()
        old = self.s.m
        before = set(self.folder.iterdir())
        with patch('server.field_station.os.replace', side_effect=OSError('locked')), self.assertRaises(OSError):
            self.rotate()
        self.assertIs(self.s.m, old)
        self.assertEqual(self.s.retired, set())
        self.assertEqual(set(self.folder.iterdir()), before)
        self.assertEqual(self.s.client.publish.call_count, 1)

    def test_pointer_tampering_stops_rollover(self):
        self.release('1' * 16)
        self.offline()
        old = self.rotate()
        self.release('2' * 16)
        self.offline()
        self.pointer.write_text(json.dumps(dict(previous=self.initial, session=self.initial)))
        with self.assertRaises(ValueError):
            self.rotate()
        self.assertEqual(self.s.m.session, old)
        self.assertEqual(self.s.client.publish.call_count, 2)
