"""Offline WebBridge protocol, evidence, history and web authorization tests.

Only a temporary station tree and simulated receiver messages are used. No
worker thread, SSH client, HTTP server, database or vehicle is started.
"""
from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi import HTTPException, Request

from agv import robotcfg
from agv.link import FakeLink
from agv.nav import Navigator
from agv.nav.navigator import ConfirmedWestStart
from agv.runner import ExploreRunner
from field02 import operator_console, transit_setup, trial_log, web_bridge as bridge
from field02.station_vehicle import StationController, check_mapped, mapped_controller
from server import field_console as api
from server.charge_trip import RAW, plan_trip
from server.field_station import FieldStation


TICKET = '1' * 32
SESSION = 'b' * 16
WEB = 'test-only_' * 4
READY = 'TEAM_READY N06 stationary. Waiting for a single N03 order.'


class WebBridgeTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'subprocess.Popen', 'sqlite3.connect'):
            self.enterContext(patch(target, side_effect=AssertionError('offline test only')))
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'AGV_TEST': 'private', 'MQTT_TEST': 'private'}, clear=True))
        self.enterContext(patch('sys.stdout', io.StringIO()))
        self.enterContext(patch.object(bridge.probe, 'STATE', self.state))
        self.enterContext(patch.object(transit_setup, 'STATE', self.state))
        self.enterContext(patch.object(operator_console, 'ROOT', self.state))
        self.enterContext(patch.object(bridge.probe, 'remote', side_effect=AssertionError('no SSH')))
        self.command = self.enterContext(patch.object(bridge, 'command', return_value=['offline-fixture']))
        self.receipt = self.enterContext(patch.object(bridge.renew_pair, 'receipt', return_value={'ack': [1, 1]}))
        self.record = self.enterContext(patch.object(bridge, 'record'))
        self.photo = self.enterContext(patch.object(bridge, 'save_photo'))
        self.thread = Mock()
        self.thread.return_value.is_alive.return_value = False
        self.enterContext(patch.object(bridge, 'threading', NS(
            Lock=threading.Lock, RLock=threading.RLock, Event=threading.Event, Thread=self.thread)))
        self.child = MagicMock()
        self.child.stdin = io.BytesIO()
        self.child.stdout = []
        self.child.poll.return_value = None
        self.child.wait.return_value = 0
        self.spawn = MagicMock()
        self.spawn.return_value.__enter__.return_value = self.child
        self.enterContext(patch.object(bridge, 'subprocess', NS(PIPE=object(), Popen=self.spawn)))

        clock = NS(monotonic=lambda: 20., time=lambda: 1700000020.)
        for module in ('field02.operator_console', 'field02.web_bridge', 'field02.trial_console',
                       'server.field_console', 'server.empty_trip', 'server.field_station',
                       'agv.nav.navigator'):
            self.enterContext(patch(module + '.time', clock))
        self.root = self.state / ('transit-' + TICKET)
        self.folder = self.root / ('station-' + SESSION)
        self.folder.mkdir(parents=True)
        (self.root / 'active-station.json').write_text(json.dumps({'session': SESSION}))
        cfg = dict(session=SESSION, slot='02', robot_id='physical-2', editor_port=8790, port=28949)
        (self.folder / 'session.json').write_text(json.dumps(cfg))
        (self.folder / 'local.key').write_text('c' * 64)
        self.svc = FieldStation(self.folder, SESSION, choose=True, slot='02')
        self.svc.config = cfg
        self.svc.link = True
        self.svc.client = Mock()
        self.svc.client.publish.return_value = NS(rc=0)
        self.svc.watchers[1] = 20.
        self.b = bridge.WebBridge(TICKET, self.folder)
        self.b.start(self.svc)
        self.web = api.FieldConsole(WEB, self.b, viewer_ready=lambda: True)

    def call(self, name='state', command=None, selection=('N06', 'E6', 'N03'), mission=None):
        post = name != 'state'
        headers = [(b'host', b'127.0.0.1:8790'), (b'x-field-session', WEB.encode())]
        data = {'confirmed': True}
        if name == 'plan':
            data.update(origin=selection[0], entry=selection[1], destination=selection[2])
        if name == 'next_order':
            data['session']=mission or self.svc.m.session
        if mission:
            headers.append((b'x-field-mission',mission.encode()))
        if post:
            headers.extend([(b'origin', b'http://127.0.0.1:8790'), (b'content-type', b'application/json')])
            if command is not None:
                data['command'] = command

        async def receive():
            return dict(type='http.request', body=json.dumps(data).encode(), more_body=False)

        req = Request(dict(type='http', method='POST' if post else 'GET', scheme='http',
                           path='/control/drive/' + name, headers=headers, client=('127.0.0.1', 1777),
                           app=NS(state=NS(field_station=self.svc, field_console=self.web))), receive)
        if post:
            task = getattr(api, name)(req)
            try:
                task.send(None)  # ASGI input is entirely in memory
            except StopIteration as result:
                response = result.value
            else:
                self.fail('unexpected asynchronous I/O')
            finally:
                task.close()
        else:
            response = api.state(req)
        self.assertNotIn(WEB.encode(), response.body)
        self.assertNotIn(('c' * 64).encode(), response.body)
        self.assertNotIn(self.b.trial.encode(), response.body)
        return json.loads(response.body)

    def kinds(self):
        return [row['kind'] for row in self.b.history()]

    def standby(self):
        self.b.child = self.child
        self.b._line('FIELD_STANDBY ' + self.b.trial)

    def running(self):
        self.standby()
        self.b.prepare()
        self.b._line(READY)
        self.b._line('FIELD_ACCEPTED ' + self.b.trial)

    def report(self, **changes):
        payload = dict(trial_id=self.b.trial, order_id=SESSION + '-transit', action='server_west',
                       stop_commanded=True, motion_detected=True, reference_stop=True,
                       reason='N03 reference stop; verify physical center')
        payload.update(changes)
        return 'TEAM_RESULT ' + json.dumps(payload)

    def test_subscribed_with_mismatched_view_has_no_release(self):
        self.b._line('FIELD_SUBSCRIBED '+self.b.trial)
        self.b._line('FIELD_VIEW_BLOCKED '+self.b.trial)
        snap=self.call()
        self.assertEqual(snap['bridge']['state'],'view_blocked')
        self.assertFalse(any(snap[name] for name in ('allow_plan','allow_prepare','allow_move','allow_grip','allow_reconnect')))
        self.b._line('FIELD_STEERING 2045c939 '+self.b.trial)
        self.standby()
        self.assertTrue(self.call()['allow_plan'])
        self.assertFalse(self.call()['allow_move'])
        self.svc.client.publish.assert_not_called()

    def test_login_notice_requires_current_standby_and_does_not_start_drive(self):
        with patch('sys.stdout', new_callable=io.StringIO) as terminal:
            self.b._line('FIELD_STANDBY unrelated')
            self.assertEqual(terminal.getvalue(), '')
            self.standby()
            notice = terminal.getvalue()
        self.assertIn('Jetson 2번 로그인 완료', notice)
        self.assertIn('8790', notice)
        self.assertIn('출발 위치 확인 요청', notice)
        self.assertNotIn(self.b.trial, notice)
        self.assertEqual(self.child.stdin.getvalue(), b'')
        self.assertFalse(self.call()['allow_move'])
        self.svc.client.publish.assert_not_called()

    def test_real_web_api_to_verified_receiver_and_operator_hold(self):
        self.assertFalse(self.call()['allow_prepare'])
        self.standby()
        self.assertTrue(self.call()['allow_plan'])
        self.assertTrue(self.call('plan')['allow_prepare'])
        self.assertEqual(self.call('prepare')['bridge']['state'], 'verifying')
        self.assertEqual(self.child.stdin.getvalue(), ('VERIFY ' + self.b.trial + '\n').encode())
        self.svc.client.publish.assert_not_called()
        self.assertFalse(self.call()['allow_move'])
        self.b._line(READY)
        self.assertFalse(self.call()['allow_move'])  # camera text alone confers no release
        self.svc.receive('conn', 'online', 20.)
        proof = ConfirmedWestStart('physical-2', 'N06', 'E6', self.b.trial, 'd' * 64, True, True, True, 20.)
        nav = Navigator.from_confirmed_start(self.svc.m.map, proof)
        link = FakeLink('physical-2')
        link.hold_ready = True
        link.publish_observation = Mock(return_value=True)
        runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                               explorer=nav, robot_id='physical-2')
        ctl = StationController(link, nav, RAW, start_node='N06')
        ctl.station_session = SESSION
        ctl.attach(runner)
        self.svc.receive('state', ctl.state(20.), 20.)
        self.assertTrue(self.call()['allow_move'])
        order = self.call('command', '이동 N03')['order']
        self.assertEqual(order, plan_trip(SESSION, 'N06', 'E6', ['N03'])[1])
        self.assertEqual(self.svc.client.publish.call_args.args[0], 'agv/physical-2/order')
        link.send(order)
        moving = ctl.step(20.1)
        self.assertEqual(runner.state, 'follow')
        self.b._line('FIELD_ACCEPTED ' + self.b.trial)
        self.svc.receive('state', moving, 20.)
        self.b.inspect_report(self.svc.status_snapshot())
        self.assertIn('progress', self.kinds())
        self.assertEqual(self.call('command', '정지')['phase'], 'HOLDING')
        self.assertEqual(self.svc.client.publish.call_args.args[0], 'agv/physical-2/hold')
        self.b.inspect_report(self.svc.status_snapshot())
        self.b._line(self.report(reference_stop=False, reason='operator stop'))
        self.assertEqual(self.call()['bridge']['state'], 'stopped')
        self.assertNotIn('parked', self.kinds())
        self.assertIn('도착 미확인', self.b.status()['message'])
        self.assertEqual(self.svc.client.publish.call_count, 2)

    def test_mapped_web_plan_and_station_receiver_share_exact_order(self):
        self.standby()
        chosen = ('N03', 'E9', 'N02')
        plan = self.call('plan', selection=chosen)
        self.assertEqual(plan['route'], ['N03', 'N02'])
        self.assertTrue(plan['allow_prepare'])
        self.call('prepare')
        name, trial, raw = self.child.stdin.getvalue().decode().strip().split(' ', 2)
        self.assertEqual((name, trial), ('VERIFY', self.b.trial))
        self.assertEqual(json.loads(raw), ['N03', 'E9', plan['route']])
        link = FakeLink('physical-2')
        link.hold_ready = True
        link.disconnect_pending = lambda: False
        link.publish_observation = Mock(return_value=True)
        ctl = mapped_controller(self.svc.m.map, robotcfg.resolve(robot='physical-2').cfg,
                                link, SESSION, json.loads(raw))
        self.svc.receive('conn', 'online', 20.)
        self.svc.receive('state', ctl.state(20.), 20.)
        self.b._line(READY)
        self.b._line('FIELD_READY ' + 'e' * 32)
        self.assertFalse(self.call()['allow_move'])
        self.svc.client.publish.assert_not_called()
        self.b._line('FIELD_READY ' + trial)
        self.assertTrue(self.call()['allow_move'])
        state = self.call('command', '이동 N02')
        self.assertEqual(state['order'], ctl.expected)
        self.svc.client.publish.assert_called_once()
        link.send(self.svc.client.publish.call_args.args[1].encode())
        ctl.step(20.1)
        self.assertTrue(check_mapped(ctl))
        self.b._line('FIELD_ACCEPTED ' + trial)
        self.assertRaises(ValueError, self.b._line, self.report())
        self.b._line(self.report(action='server_map', nodes=plan['route'], reference_stop=False,
                                 reason='operator stop'))
        self.assertEqual(self.record.call_args.args[0]['target'], 'N02')
        self.assertFalse(self.call()['allow_move'])
        self.assertFalse(self.call()['can_next'])
        with self.assertRaises(HTTPException):
            self.call('next_order',mission=SESSION)
        self.svc.receive('conn','offline',20.)
        self.assertFalse(self.call()['can_next'])
        self.b._line('FIELD_IDLE '+trial)
        self.assertTrue(self.call()['can_next'])
        rotated=self.call('next_order',mission=SESSION)
        new=rotated['session']
        self.assertNotEqual(new,SESSION)
        self.assertEqual(rotated['phase'],'WAIT')
        self.assertEqual(rotated['route'],[])
        self.assertFalse(any(rotated[k] for k in ('allow_move','sent','allow_prepare','can_next')))
        self.assertEqual(self.child.stdin.getvalue().decode().splitlines()[-1],
                         'NEXT '+trial+' '+new+' '+self.b.trial)
        self.assertTrue((self.folder/'armed.json').is_file())
        self.assertTrue((self.folder/'submitted.json').is_file())
        self.assertFalse((self.folder/new/'armed.json').exists())
        self.svc.client.publish.assert_called_once()
        self.b._line('FIELD_STANDBY '+trial)
        self.assertFalse(self.call()['allow_plan'])
        self.b._line('FIELD_SUBSCRIBED '+self.b.trial)
        self.b._line('FIELD_STANDBY '+self.b.trial)
        self.assertTrue(self.call()['allow_plan'])
        for action in ('next_order','plan','prepare','command'):
            with self.assertRaises(HTTPException):
                self.call(action,command='이동 N02' if action=='command' else None,mission=SESSION)
        self.assertTrue(self.call('plan',selection=chosen,mission=new)['allow_prepare'])
        self.call('prepare',mission=new)
        self.b._line('FIELD_READY '+self.b.trial)
        self.assertFalse(self.call()['allow_move'])
        second=mapped_controller(self.svc.m.map,robotcfg.resolve(robot='physical-2').cfg,
                                 link,new,json.loads(raw))
        self.svc.receive('conn','online',20.)
        self.svc.receive('state',second.state(20.),20.)
        self.assertTrue(self.call()['allow_move'])
        second_order=self.call('command','이동 N02',mission=new)['order']
        self.assertEqual(second_order['order_id'],new+'-transit')
        self.assertEqual(self.svc.client.publish.call_count,2)
        self.assertTrue((self.folder/new/'armed.json').is_file())
        self.assertTrue((self.folder/new/'submitted.json').is_file())
        self.assertEqual(self.call('command','정지',mission=SESSION)['phase'],'HOLDING')

    def test_mock_receiver_pending_receipt_result_and_separate_trial_evidence(self):
        self.receipt.side_effect = lambda root: dict(pending=True, ticket=TICKET)

        def responses():
            yield ('FIELD_SUBSCRIBED ' + self.b.trial + '\r\n').encode()
            yield ('FIELD_STANDBY ' + self.b.trial + '\r\n').encode()
            self.b.prepare()
            yield (READY + '\n').encode()
            yield ('FIELD_ACCEPTED ' + self.b.trial + '\n').encode()
            yield (self.report() + '\n').encode()
            yield b'AGV_STOP_PHOTO inert\n'

        self.child.stdout = responses()
        self.b._receiver()
        self.command.assert_called_once_with(TICKET, self.b.trial, west=True, paired=True, web=True)
        self.assertFalse({'AGV_TEST', 'MQTT_TEST'} & self.spawn.call_args.kwargs['env'].keys())
        self.assertIsNone(self.b.child)
        self.assertEqual(self.b.state, 'stopped')
        self.assertEqual(json.loads((self.root / bridge.renew_pair.VERIFIED).read_bytes()),
                         {'ticket': TICKET, 'ack': [1, 1]})
        self.assertEqual(json.loads((self.folder / 'armed.json').read_bytes())['trial'], self.b.trial)
        folder = self.state / 'trials' / self.b.trial
        self.assertEqual((folder / 'exit.txt').read_text(), '0')
        self.photo.assert_called_once_with(folder, 'AGV_STOP_PHOTO inert')
        evidence = trial_log.read_evidence(folder / 'evidence.json')
        self.record.assert_called_once_with(evidence)
        self.assertEqual((evidence['trial_id'], evidence['target']), (self.b.trial, 'N03'))
        self.assertFalse(evidence['stopped_confirmed'] or evidence['reached_confirmed'])
        self.assertEqual([r['event_type'] for r in trial_log.observations(evidence, 1700000021.)],
                         ['MOVE', 'ACTION'])
        self.assertEqual(self.kinds().count('motion'), 1)
        self.assertNotIn('parked', self.kinds())
        self.assertRaises(ValueError, self.b.reconnect)
        self.svc.client.publish.assert_not_called()

    def test_login_failure_reconnects_with_new_trial_no_implicit_prepare(self):
        previous = self.b.trial
        self.child.wait.return_value = 255
        self.child.stdout = [b'RuntimeError: relay secret-never-store\n']
        self.b._receiver()
        self.assertEqual(self.b.status()['state'], 'error')
        self.assertNotIn('secret-never-store', str(self.b.history()))
        self.assertTrue(self.call()['allow_reconnect'])
        self.assertEqual(self.call('reconnect')['bridge']['state'], 'connecting')
        self.assertNotEqual(previous, self.b.trial)
        self.b._line('FIELD_STANDBY ' + previous)
        self.assertEqual(self.b.state, 'connecting')
        self.assertFalse(self.b.approved or self.b.armed or self.b.accepted)
        self.assertEqual(self.child.stdin.getvalue(), b'')
        self.svc.client.publish.assert_not_called()

    def test_expiry_after_verification_does_not_reconnect_or_log_a_trip(self):
        def replies():
            yield ('FIELD_STANDBY ' + self.b.trial + '\n').encode()
            self.b.prepare()
            yield (READY + '\n').encode()
            yield b'TimeoutError: no order within operator window\n'

        self.child.stdout = replies()
        self.child.wait.return_value = 1
        self.b._receiver()
        self.assertTrue(self.b.armed)
        self.assertFalse(self.b.accepted or self.b.result)
        self.assertEqual(self.b.status()['state'], 'error')
        self.assertRaises(ValueError, self.b.reconnect)
        state = self.call()
        self.assertFalse(state['allow_prepare'] or state['allow_move'] or state['allow_reconnect'])
        self.assertTrue((self.folder / 'armed.json').is_file())
        self.assertFalse((self.b.evidence / 'result.json').exists())
        self.record.assert_not_called()
        self.svc.client.publish.assert_not_called()

    def test_failed_verify_write_blocks_retry_and_motion_but_allows_stop(self):
        self.standby()
        self.call('plan')
        self.child.stdin.write = Mock(side_effect=BrokenPipeError('test receiver disconnected'))
        with self.assertRaises(HTTPException) as error:
            self.call('prepare')
        self.assertEqual(error.exception.status_code, 409)
        self.assertTrue(self.b.approved)
        self.assertFalse(self.b.armed)
        for operation, command in (('prepare', None), ('reconnect', None), ('command', '이동 N03')):
            with self.subTest(operation=operation), self.assertRaises(HTTPException) as error:
                self.call(operation, command)
            self.assertEqual(error.exception.status_code, 409)
        self.child.stdin.write.assert_called_once()
        self.svc.client.publish.assert_not_called()
        self.assertIn('error', self.kinds())
        self.assertFalse(self.call('command', '정지')['allow_move'])
        self.assertIn('stop', self.kinds())

    def test_no_implicit_verification_or_out_of_order_acknowledgement(self):
        self.assertRaises(ValueError, self.b.prepare)
        self.assertRaises(ValueError, self.b._line, READY)
        self.assertRaises(ValueError, self.b._line, 'FIELD_ACCEPTED ' + self.b.trial)
        self.assertRaises(ValueError, self.b._line, self.report())
        self.b.pending = True
        self.assertRaises(ValueError, self.standby)
        self.b.pending = False
        self.standby()
        self.b.prepare()
        self.assertRaises(ValueError, self.b.prepare)
        for wrong in (READY.replace('N06', 'N03'), READY + ' extra', READY[:-1]):
            self.b._line(wrong)
        self.assertEqual(self.b.status()['state'], 'verifying')
        self.assertFalse(self.b.armed)
        self.assertFalse((self.state / 'trials').exists())
        self.b._line(READY)
        self.assertTrue((self.state / 'trials' / self.b.trial).is_dir())
        self.assertRaises(ValueError, self.b._line, READY)
        self.b._line('FIELD_ACCEPTED ' + 'f' * 32)
        self.assertFalse(self.b.accepted)
        self.assertRaises(ValueError, self.b.reconnect)
        self.assertEqual(self.child.stdin.getvalue().count(b'VERIFY '), 1)

    def test_result_identity_and_brake_required_no_duplicate_record(self):
        self.running()
        for change in (dict(trial_id='0' * 32), dict(order_id='other-transit'), dict(action='server_pivot'),
                       dict(stop_commanded=False), dict(stop_commanded=1), dict(motion_detected=1)):
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                self.b._line(self.report(**change))
        self.assertFalse(self.b.result)
        self.record.assert_not_called()
        self.record.side_effect = bridge.sqlite3.OperationalError('test journal unavailable')
        item = self.report(motion_detected=False, reference_stop=False, reason='line lost')
        self.b._line(item)
        self.assertRaises(ValueError, self.b._line, item)
        self.assertEqual(self.record.call_count, 1)
        self.assertNotIn('motion', self.kinds())
        self.assertIn('journal', self.kinds())
        self.assertIsNone(self.record.call_args.args[0]['motion_confirmed_at'])
        self.assertTrue((self.b.evidence / 'result.json').is_file())

    def test_delivery_progress_parking_and_hold_have_distinct_audit_rows(self):
        row = dict(agv_id='AGV_02', position_valid=True, current_node='N06', status='moving')
        self.b.delivered(dict(type='other', data=row))
        for invalid in (dict(agv_id='AGV_01'), dict(position_valid=False),
                        dict(current_node='D06'), dict(status='unknown')):
            self.b.delivered(dict(type='robot.state', data=dict(row, **invalid)))
        self.assertNotIn('unreal', self.kinds())
        packet = dict(type='robot.state', data=row)
        snap = dict(phase='TO_N03', robot=dict(link='ONLINE', age=.1, node='J06'),
                    last=dict(order_id=SESSION + '-transit', status='MOVING'))
        self.b.inspect_report(dict(snap, robot=dict(snap['robot'], age=.5)))
        self.b.inspect_report(dict(snap, last=dict(snap['last'], order_id='prior')))
        self.assertNotIn('progress', self.kinds())
        parked = dict(phase='PARKED', robot=dict(link='ONLINE', age=.1, node='N03'),
                      last=dict(order_id=SESSION + '-transit', status='IDLE'),
                      route_check=dict(verdict='verified', patch='N03'))
        self.b.inspect_report(dict(parked, route_check={}))
        self.assertNotIn('parked', self.kinds())
        for _ in range(2):
            self.b.delivered(packet)
            self.b.inspect_report(snap)
            self.b.inspect_report(parked)
            self.b.inspect_report(dict(snap, phase='HOLDING'))
        for kind in ('unreal', 'progress', 'parked', 'stop'):
            self.assertEqual(self.kinds().count(kind), 1)

    def test_close_forbids_an_approved_trial_from_restarting(self):
        self.standby()
        self.b.prepare()
        self.b.close()
        self.child.terminate.assert_called_once()
        self.assertRaises(ValueError, self.b.prepare)
        self.assertRaises(ValueError, self.b.reconnect)
        self.svc.client.publish.assert_not_called()

    def test_history_keeps_disk_rows_across_sessions_and_bounds_browser_window(self):
        path = self.state / 'drive-history.jsonl'
        for i in range(105):
            self.b.log('test', str(i))
        with path.open('a', encoding='utf8') as stream:
            stream.write('not-json\n{"kind":"incomplete"}\n{"kind":')
        next_log = bridge.History(path, 'f' * 16)
        self.assertEqual(next_log.snapshot(), self.b.history())
        next_log.write('session', '새 세션')
        rows = next_log.snapshot()
        self.assertEqual(len(rows), 100)
        self.assertEqual([r['session'] for r in rows[-2:]], [SESSION, 'f' * 16])
        self.assertGreater(len(path.read_bytes().splitlines()), 105)
        self.assertIsNotNone(datetime.fromisoformat(rows[-1]['ts']).tzinfo)
        self.assertEqual(bridge.History(path, 'f' * 16).snapshot(), rows)


if __name__ == '__main__':
    unittest.main()
