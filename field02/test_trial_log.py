"""Physical-2 operation log tests. All database access is confined to a temporary fixture."""
from contextlib import closing, redirect_stdout
import ast
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

from field02 import trial_console as console
from field02 import trial_log as trial
from server.live_route_store import LiveRouteStore
from server.operation_log_api import create_log_router
from server.operation_log_store import OperationLogStore


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = dict(robot='physical-2', trial_id='ab' * 16, target='N06',
               motion_detected=True, motion_source='floor_camera', motion_confirmed_at=1700000000.5,
               stop_commanded=True, stopped_confirmed=False, reached_confirmed=False, reason='line_lost')


class EvidenceTests(unittest.TestCase):
    def test_preview_never_touches_a_database_and_rejects_duplicate_fields(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'evidence.json'
        path.write_text(json.dumps(EXAMPLE), encoding='utf8')
        with patch.object(trial, 'physical_journal', side_effect=AssertionError('no DB in preview')), \
                patch.object(sqlite3, 'connect', side_effect=AssertionError('no SQLite in preview')), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(trial.main([str(path)]), 0)
        self.assertEqual(json.loads(out.getvalue())['mode'], 'dry-run')
        path.write_text('{"robot":"physical-1","robot":"physical-2"}', encoding='utf8')
        self.assertRaises(ValueError, trial.read_evidence, path)

    def test_bad_evidence_never_enters_record_transaction(self):
        with patch.object(trial, 'physical_journal', side_effect=AssertionError('no DB for bad evidence')):
            for bad in [dict(robot='physical-1'), dict(target='D06'), dict(target='N09'),
                        dict(trial_id='AB' * 16), dict(trial_id='0' * 31), dict(motion_detected=1),
                        dict(motion_source='motor'), dict(motion_confirmed_at=None), dict(stop_commanded='yes'),
                        dict(stopped_confirmed=1), dict(reached_confirmed='true'), dict(reason='\nMOVE'),
                        dict(motion_confirmed_at=float('nan')), dict(motion_confirmed_at=1e12),
                        dict(motion_confirmed_at=True), dict(extra='order')]:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    trial.record(dict(EXAMPLE, **bad))

    def test_only_detected_motion_and_both_endpoint_checks_can_report_arrival(self):
        for mask in range(16):
            flags = {key: bool(mask & (1 << i)) for i, key in enumerate(trial.FLAGS)}
            evidence = dict(EXAMPLE, **flags)
            if not flags['motion_detected']:
                evidence['motion_confirmed_at'] = None
            logs = trial.observations(evidence, 1700000010.)
            kinds = [row['event_type'] for row in logs]
            with self.subTest(flags=flags):
                self.assertEqual('MOVE' in kinds, flags['motion_detected'])
                arrived = flags['motion_detected'] and flags['stopped_confirmed'] and flags['reached_confirmed']
                self.assertEqual('ARRIVAL' in kinds, arrived)
                self.assertEqual(kinds[-1], 'ARRIVAL' if arrived else 'ACTION')
                self.assertTrue(all(r['current_node'] is None for r in logs if r['event_type'] != 'ARRIVAL'))


class BlueConsoleTests(unittest.TestCase):
    """In-memory prompts and synthetic trial files only. No devices or sockets."""
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(console, 'STATE', self.root))
        self.shell = self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no process')))
        self.enterContext(patch.object(console, 'target', return_value='test@offline'))
        self.source = self.root/'trials'/console.BLUE_FROM
        self.source.mkdir(parents=True)
        self.arrival = dict(EXAMPLE, trial_id=self.source.name, target='N03',
                            stopped_confirmed=True, reached_confirmed=True)
        self.report = dict(reason='N03_blue_reference_stop', stop_commanded=True, motion_detected=True,
                           red_exit=True, red_motion=True, blue_edge=185.)
        self.hashes = self.enterContext(patch.object(console, 'BLUE_RECORDS', {}))
        self.pin('arrival.json', self.arrival)
        self.pin('result.json', self.report)

    def pin(self, name, contents):
        raw = json.dumps(contents).encode()
        (self.source/name).write_bytes(raw)
        self.hashes[name] = hashlib.sha256(raw).hexdigest()

    def test_single_mode_requires_explicit_enable_and_unchanged_latest_confirmation(self):
        self.assertRaises(ValueError, console.command, False, blue02=True)
        self.assertRaises(ValueError, console.command, True, align03=True, blue02=True)
        console.check_blue_origin()
        for name, contents, changes in (
                ('arrival.json', self.arrival, [dict(trial_id='1'*32), dict(robot='physical-1'),
                                                dict(target='N06'), dict(stopped_confirmed=False),
                                                dict(reached_confirmed=False), dict(motion_detected=1)]),
                ('result.json', self.report, [dict(blue_edge=184.), dict(red_exit=False),
                                              dict(reason='timeout'), dict(stop_commanded=False)])):
            for change in changes:
                self.pin(name, dict(contents, **change))
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    console.check_blue_origin()
            self.pin(name, contents)
            (self.source/name).write_bytes((self.source/name).read_bytes()+b' ')
            self.assertRaises(RuntimeError, console.check_blue_origin)
            self.pin(name, contents)
        (self.source.parent/('c'*32)).mkdir()
        self.assertRaises(RuntimeError, console.check_blue_origin)
        self.shell.assert_not_called()

    def test_command_only_embeds_the_selected_supervisor(self):
        name = 'abcdef1-01234567'
        release = dict(path=name, robot='physical-2', drive={'ok': True})
        verified = dict(release=name, robot='physical-2', verified=True)
        (self.root/'release.json').write_text(json.dumps(release))
        (self.root/'calibration.json').write_text(json.dumps(verified))
        for rel in ('agv/patch_exit.py', 'field02/approach.py', 'field02/floor_motion.py',
                    'field02/align03.py'):
            (self.root/rel).parent.mkdir(exist_ok=True)
            (self.root/rel).write_bytes((PROJECT/rel).read_bytes())
        (self.root/'field02/blue02.py').write_bytes(
            b'def check_blue(cam,cfg): pass\ndef run_blue(cam,cfg,motors,frames,details): pass\n')
        with patch.object(console, 'ROOT', self.root):
            for blue, flag in ((True, '--blue-n02'), (False, '--align-n03')):
                cmd = console.command(True, blue02=blue, align03=not blue)
                args = shlex.split(cmd[-1])
                self.assertEqual(args[-2:], ['--enable-motors', flag])
                bootstrap = ast.parse(args[-3])
                encoded = max((n.value for n in ast.walk(bootstrap)
                               if isinstance(n, ast.Constant) and isinstance(n.value, str)), key=len)
                source = zlib.decompress(base64.b64decode(encoded))
                defs = {n.name for n in ast.parse(source, feature_version=(3, 6)).body
                        if isinstance(n, ast.FunctionDef)}
                self.assertEqual({'check_blue', 'run_blue'} <= defs, blue)
                self.assertEqual('align_03' in defs, not blue)
                self.assertFalse({'run_route', 'continue_03'} & defs)
                self.assertIn('floor_motion', defs)
        self.shell.assert_not_called()

    def test_local_token_and_second_stationary_check_precede_one_blue_call(self):
        from agv import hw
        from field02 import approach

        pose = approach.robotcfg.resolve(robot='physical-2').cfg['arm']['drive_measured_deg']
        self.enterContext(patch.object(approach.drive_02, 'check_identity'))
        self.enterContext(patch.object(approach.drive_02, 'camera_pose', return_value=pose))
        self.enterContext(patch.object(hw, 'open_camera', return_value=Mock()))
        make = self.enterContext(patch.object(hw, 'make_motors'))
        check = self.enterContext(patch.object(approach, 'check_blue', create=True, return_value=160.))
        self.enterContext(patch.object(approach, 'floor_motion', create=True, return_value=(False, {})))
        self.enterContext(patch('cv2.setNumThreads'))
        stdout = io.StringIO()
        stdout.isatty = lambda: True
        self.enterContext(redirect_stdout(stdout))
        self.enterContext(patch.object(approach, 'sys', SimpleNamespace(
            argv=['approach', '--enable-motors', '--blue-n02'], platform='offline',
            stdin=SimpleNamespace(isatty=lambda: True), stdout=stdout)))

        def simulated(camera, cfg, motors, frames, details):
            details.update(blue_motion=True)
            return 'test stop', None

        run = self.enterContext(patch.object(approach, 'run_blue', create=True, side_effect=simulated))
        for token in ('N03', 'N06', ''):
            with patch('builtins.input', return_value=token), self.assertRaises(RuntimeError):
                approach.main()
        check.side_effect = [160., 166.]
        with patch('builtins.input', return_value='N02'), self.assertRaises(RuntimeError):
            approach.main()
        make.assert_not_called()
        run.assert_not_called()
        check.side_effect = None
        for token in ('N02', 'n02'):
            check.reset_mock()
            make.reset_mock()
            run.reset_mock()
            with patch('builtins.input', return_value=token):
                approach.main()
            self.assertEqual(check.call_count, 2)
            make.assert_called_once()
            run.assert_called_once()
            make.return_value.stop.assert_called_once()
            report = json.loads(stdout.getvalue().rsplit('AGV_TRIAL ', 1)[1])
            self.assertIs(report['motion_detected'], True)
            self.assertIs(report['stop_commanded'], True)
        self.shell.assert_not_called()

    def test_blue_result_reserves_one_trial_and_requires_manual_arrival_confirmation(self):
        self.shell.side_effect = None
        remote = self.shell.return_value.__enter__.return_value
        remote.wait.return_value = 0
        remote.stdout = [b'N02 pass\n', b'AGV_TRIAL {"motion_detected":true,"stop_commanded":true,'
                         b'"blue_motion":true,"reason":"blue exit"}\n']
        with patch('sys.argv', ['trial_console', '--enable-motors', '--blue-n02']), \
                patch.object(console, 'command', return_value=['fake']), \
                patch.object(trial, 'record', return_value=[]) as record, redirect_stdout(io.StringIO()):
            self.assertEqual(console.main(), 0)
            self.assertRaises(FileExistsError, console.main)
        self.shell.assert_called_once()
        record.assert_called_once()
        evidence = record.call_args.args[0]
        self.assertEqual(evidence['target'], 'N02')
        rows = trial.observations(evidence, evidence['motion_confirmed_at']+1.)
        self.assertEqual([e['event_type'] for e in rows], ['MOVE', 'ACTION'])
        self.assertTrue(all(e['current_node'] is None for e in rows))


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(trial, 'ROOT', self.root))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no process')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no connections')))
        self.config = self.root / 'server/examples/live_two_towers.json'
        self.config.parent.mkdir(parents=True)
        self.config.write_bytes((PROJECT / 'server/examples/live_two_towers.json').read_bytes())
        (self.root / '.env.pi').write_text('AGV_JETSON_02=physical-2\n', encoding='utf8')
        self.db = self.root / 'data/live-two-towers-routes.sqlite3'
        self.db.parent.mkdir()
        self.store = OperationLogStore(self.db, {})
        self.routes = LiveRouteStore(self.db, json.loads((PROJECT / 'maps/mat_ssafy_v3.json').read_bytes()),
                                     operation_logs=self.store)

    def test_existing_log_api_receives_only_new_stages_without_route_or_stock_changes(self):
        entry = self.root / 'evidence.json'
        entry.write_text(json.dumps(EXAMPLE), encoding='utf8')
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(trial.main([str(entry), '--record']), 0)
        self.assertEqual(json.loads(out.getvalue())['count'], 2)
        self.assertEqual(trial.record(EXAMPLE), [])
        api = create_log_router(lambda req: SimpleNamespace(operation_logs=self.store))
        get = next(r.endpoint for r in api.routes if r.path == '/logs')
        fetched = json.loads(get(None, after_id=0, limit=200, agv_id='AGV_02').body)
        self.assertEqual([row['event_type'] for row in fetched['logs']], ['MOVE', 'ACTION'])
        self.assertEqual(fetched['logs'][0]['timestamp'], '2023-11-14T22:13:20.500000+00:00')
        self.assertIn('정지 명령 전송', fetched['logs'][1]['message'])
        self.assertIn('실물 정차 미확인', fetched['logs'][1]['message'])
        self.assertTrue(all(row['source'] == 'physical_observation' for row in fetched['logs']))
        arrived = dict(EXAMPLE, stopped_confirmed=True, reached_confirmed=True, reason='confirmed')
        self.assertEqual(len(trial.record(arrived)), 1)
        self.assertEqual(trial.record(arrived), [])
        self.assertEqual(trial.record(EXAMPLE), [])
        new = json.loads(get(None, after_id=fetched['next_after_id'], limit=200, agv_id='AGV_02').body)
        self.assertEqual([(x['event_type'], x['current_node']) for x in new['logs']], [('ARRIVAL', 'N06')])
        self.assertEqual(self.store.query()['logs'][:2], fetched['logs'])
        with closing(sqlite3.connect(self.db)) as db:
            for table in ('live_legs', 'live_inbox', 'live_idle', 'allocation_outbox', 'tasks'):
                self.assertIsNone(db.execute('SELECT 1 FROM ' + table).fetchone())
        self.assertFalse((self.db.parent / 'live-two-towers-inventory.sqlite3').exists())

    def test_unconfirmed_command_then_operator_confirmation_and_distinct_second_trial(self):
        command = dict(EXAMPLE, motion_detected=False, motion_confirmed_at=None, reason="'; DROP TABLE tasks; --")
        pending, = trial.record(command)
        self.assertEqual(pending['event_type'], 'ACTION')
        self.assertIn(command['reason'], pending['message'])
        self.assertEqual(trial.record(command), [])
        moved = dict(EXAMPLE, motion_source='operator', stopped_confirmed=True)
        self.assertEqual([r['event_type'] for r in trial.record(moved)], ['MOVE','ACTION'])
        for conflict in (dict(target='N03'), dict(motion_source='floor_camera'), dict(motion_confirmed_at=1.)):
            self.assertRaises(ValueError, trial.record, dict(moved, **conflict))
        second = dict(EXAMPLE, target='N03', trial_id='cd' * 16, stopped_confirmed=True, reached_confirmed=True)
        self.assertEqual([r['event_type'] for r in trial.record(second)], ['MOVE','ARRIVAL'])
        self.assertEqual(len(self.store.query(run_id=second['trial_id'])['logs']), 2)
        third = dict(second, target='N02', trial_id='ef' * 16)
        blue = trial.record(third)
        self.assertEqual([(row['event_type'], row['current_node']) for row in blue],
                         [('MOVE', None), ('ARRIVAL', 'N02')])
        self.assertEqual(trial.record(third), [])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM tasks').fetchone())

    def test_rejects_simulation_changed_route_destination_and_unexpected_triggers(self):
        with patch.dict(os.environ, AGV_LIVE_DEMO='1'):
            self.assertRaises(ValueError, trial.record, EXAMPLE)
        spec = json.loads(self.config.read_bytes())
        for change in (dict(robots={'physical-2': {}}), dict(dispatch_enabled=True),
                       dict(route_database='../../data/live-two-towers-inventory.sqlite3')):
            self.config.write_text(json.dumps(dict(spec, **change)), encoding='utf8')
            self.assertRaises(ValueError, trial.record, EXAMPLE)
        self.config.write_text(json.dumps(spec), encoding='utf8')
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('CREATE TRIGGER unexpected AFTER INSERT ON operation_logs BEGIN SELECT 1; END')
        self.assertRaises(ValueError, trial.record, EXAMPLE)
        self.assertEqual(self.store.query()['logs'], [])

    def test_existing_database_is_required(self):
        self.db.unlink()
        self.assertRaises(ValueError, trial.record, EXAMPLE)
        self.assertFalse(self.db.exists())
