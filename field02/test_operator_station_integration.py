"""In-process console -> FastAPI handlers -> team station -> simulated receiver.

No server, socket, camera, motor or subprocess. Files live in a temporary
test tree. Landmark observations below are synthetic, not field evidence.
"""
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid

from fastapi import HTTPException, Request

from agv import robotcfg
from agv.link import FakeLink
from agv.nav import Navigator
from agv.nav.navigator import ConfirmedWestStart
from agv.runner import ExploreRunner
from field02 import operator_console as console
from field02.station_checks import assert_order
from field02.station_vehicle import StationController
from server import integrated_station as api
from server.charge_trip import RAW, plan_trip
from server.field_station import FieldStation


TICKET = 'a' * 32
SESSION = 'e' * 16
TEST_KEY = 'c' * 64


class OperatorStationIntegration(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'subprocess.Popen'):
            self.enterContext(patch(target, side_effect=AssertionError('offline test only')))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('AGV_OBSERVATION_API_TOKEN', None)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(console, 'ROOT', self.root))
        self.enterContext(patch.object(console, '_tty', return_value=True))
        self.output = self.enterContext(patch('sys.stdout', io.StringIO()))
        self.http = self.enterContext(patch.object(console, 'HTTPConnection'))
        self.http.return_value.getresponse.side_effect = self.respond
        self.now = 10.
        clock = NS(monotonic=lambda: self.now, time=lambda: 1000. + self.now)
        for module in ('field02.operator_console', 'server.field_station',
                       'server.empty_trip', 'agv.nav.navigator'):
            self.enterContext(patch(module + '.time', clock))

        self.parent = self.root / ('transit-' + TICKET)
        self.folder = self.parent / ('station-' + SESSION)
        self.folder.mkdir(parents=True)
        self.selector = self.parent / 'active-station.json'
        self.selector.write_text(json.dumps({'session': SESSION}), encoding='ascii')
        # An old reset record belongs to the original folder only.
        (self.parent / 'west-session.json').write_text(
            json.dumps(dict(previous='f' * 16, session='b' * 16)), encoding='ascii')
        config = dict(slot='02', robot_id='physical-2', session=SESSION,
                      editor_port=8790, port=28949, host='127.0.0.1')
        (self.folder / 'session.json').write_text(json.dumps(config), encoding='ascii')
        (self.folder / 'local.key').write_text(TEST_KEY, encoding='ascii')
        self.station = FieldStation(self.folder, SESSION, choose=True, slot='02')
        self.station.config = config
        self.station.client = NS(publish=self.publish)
        self.station.link = True
        self.station.watchers[1] = self.now
        self.station.receive('conn', 'online', self.now)

        self.posts, self.orders, self.holds, self.pending, self.events = [], [], [], [], []
        proof = ConfirmedWestStart('physical-2', 'N06', 'E6', uuid.uuid4().hex,
                                   'a' * 64, True, True, True, self.now)
        self.nav = Navigator.from_confirmed_start(self.station.m.map, proof)
        self.link = FakeLink('physical-2')
        self.link.hold_ready = True
        self.link.poll_route_holds = self.poll_holds
        self.link.publish_state = lambda msg: self.report('state', msg)
        self.link.publish_observation = lambda msg: self.report('obs', msg)
        self.link.publish_event = lambda msg: self.report('event', msg)
        self.runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                                    explorer=self.nav, robot_id='physical-2')
        self.ctl = StationController(self.link, self.nav, RAW, start_node='N06')
        self.ctl.station_session = SESSION
        self.ctl.attach(self.runner)
        self.ctl.step(self.now)
        self.assertIsNone(assert_order(self.ctl))
        self.assertEqual(self.station.m.origin, ('N06', 'E6'))

    def respond(self):
        """Use real access checks and handlers with a synchronous ASGI body."""
        self.assertEqual(self.http.call_args.args, ('127.0.0.1', 8790))
        call = self.http.return_value.request.call_args
        method, path = call.args
        headers = [(b'host', b'127.0.0.1:8790')]
        headers.extend((k.lower().encode(), v.encode()) for k, v in call.kwargs.get('headers', {}).items())
        scope = dict(type='http', method=method, path=path, client=('127.0.0.1', 1234),
                     app=NS(state=NS(field_station=self.station)), headers=headers)

        async def body():
            return dict(type='http.request', body=call.kwargs['body'], more_body=False)

        request = Request(scope, body)
        code = 200
        if (method, path) == ('GET', '/status'):
            raw = api.status(request).body
        else:
            self.assertEqual((method, path), ('POST', '/command'))
            self.posts.append(json.loads(call.kwargs['body'])['command'])
            # Both the body and handler complete inline. A new asyncio loop
            # could itself open a socket pair, so deliberately avoid one.
            handler = api.command(request)
            try:
                handler.send(None)
            except StopIteration as result:
                raw = json.dumps(result.value).encode()
            except HTTPException as exc:
                code, raw = exc.status_code, b'{}'
            else:
                self.fail('unexpected asynchronous I/O')
            finally:
                handler.close()
        return NS(status=code, read=lambda n: raw[:n])

    def publish(self, topic, payload, *, qos, retain):
        self.assertEqual((qos, retain), (1, False))
        if topic == 'agv/physical-2/order':
            self.orders.append(json.loads(payload))
            self.link.send(payload.encode('utf8'))
        else:
            self.assertEqual(topic, 'agv/physical-2/hold')
            self.holds.append(json.loads(payload))
            self.pending.append(self.holds[-1])
        return NS(rc=0)

    def poll_holds(self):
        holds, self.pending = self.pending, []
        return holds

    def report(self, kind, msg):
        if kind == 'event':
            self.events.append(msg)
        self.station.receive(kind, json.loads(json.dumps(msg)), self.now)
        return True

    def run_console(self, *answers, ticket=False):
        with patch('builtins.input', side_effect=list(answers) + ['종료']):
            self.assertEqual(console.main([TICKET] if ticket else []), 0)
        for secret in (TICKET, SESSION, TEST_KEY, self.ctl.session):
            self.assertNotIn(secret, self.output.getvalue())

    def tick(self):
        self.now = round(self.now + .25, 2)
        self.station.watchers[1] = self.now
        self.ctl.step(self.now)
        self.station.tick(self.now)

    def dispatch(self):
        self.run_console('이동 N03', '현장 확인')
        order = plan_trip(SESSION, 'N06', 'E6', ['N03'])[1]
        self.assertEqual(self.orders, [order])
        self.assertEqual(self.station.m.targets, ['N03'])
        self.assertEqual(json.loads((self.folder / 'submitted.json').read_bytes()), order)
        self.assertIn('관제가 N03 이동 주문을 접수했습니다', self.output.getvalue())
        self.tick()
        self.assertEqual(assert_order(self.ctl), order)
        self.assertEqual((self.runner.state, self.nav.where()['edge']), ('follow', 'E7'))
        self.assertEqual(self.station.status_snapshot()['phase'], 'TO_N03')

    def test_selected_empty_trip_to_parked_does_not_replay(self):
        self.dispatch()
        r, nav = self.runner, self.nav
        r.odo += nav.m.edges['E7']['len']
        nav.on_split('left', r.odo)
        r.route_observations.row([110., 210.], True)
        r.route_observations.row([112.], True)
        r.route_observations.split('left', 'left')
        self.tick()
        self.assertEqual(assert_order(self.ctl), self.orders[0])
        r.odo += nav.m.edges['E8']['len']
        nav.on_merge(r.odo)
        r.odo += nav.m.edges['E9']['len']
        nav.on_patch('red', r.odo)
        r.route_observations.patch('red')
        stop = nav.pop_stop()
        r.odo = stop['pos']
        self.assertTrue(r.hold(stop['reason']))
        self.tick()
        self.assertEqual(assert_order(self.ctl), self.orders[0])
        status = self.station.status_snapshot()
        self.assertEqual((status['phase'], status['robot']['node']), ('PARKED', 'N03'))
        self.assertEqual(status['route_check']['verdict'], 'verified')
        self.assertEqual([e['stopped_at'] for e in self.events], ['N03'])
        self.run_console('상태', '이동 N03', '현장 확인', '이동 N02', ticket=True)
        self.assertIn('N03 정차 보고', self.output.getvalue())
        self.assertEqual(self.posts, ['이동 N03'])
        self.assertEqual(self.ctl.n_orders, 1)

    def test_scoped_hold_not_a_successful_arrival(self):
        self.dispatch()
        self.run_console('정지', '상태')
        self.assertEqual(self.station.status_snapshot()['phase'], 'HOLDING')
        self.assertIn('아직 확인되지 않았습니다', self.output.getvalue())
        self.assertEqual(self.holds, [dict(robot_session=self.ctl.session, seq=1,
                                          order_id=SESSION + '-transit', map_id=console.MAP)])
        self.tick()
        self.assertEqual((self.runner.state, self.runner.hold_reason), ('hold', 'nav_off_route'))
        self.tick()
        self.assertEqual(self.ctl.error, 'nav_off_route')
        self.assertIn(self.station.m.phase, ('REPLAN', 'LOCATING'))
        self.assertFalse(self.events)
        self.run_console('정지', '이동 N03', '현장 확인')
        self.assertEqual((len(self.orders), len(self.holds)), (1, 1))

    def test_simultaneous_order_and_stop_preempt_first_resume(self):
        # Both topics have arrived, but the receiver has not yet polled
        # either queue. The stop must not be discarded before book.commit.
        self.run_console('이동 N03', '현장 확인', '정지')
        self.assertEqual((len(self.link.inbox), len(self.pending)), (1, 1))
        self.assertEqual(self.station.status_snapshot()['phase'], 'HOLDING')
        self.assertIn('아직 확인되지 않았습니다', self.output.getvalue())
        with patch.object(self.runner, 'resume', wraps=self.runner.resume) as resume:
            self.tick()
            self.assertEqual((self.runner.state, self.runner._sent), ('hold', (0., 0.)))
            with self.assertRaises(ValueError):
                assert_order(self.ctl)
            self.link.send(self.orders[0])  # delayed QoS 1 delivery
            self.tick()
            self.assertEqual((self.runner.state, self.runner._sent), ('hold', (0., 0.)))
            resume.assert_not_called()
        self.assertFalse(self.events)
        self.assertFalse(self.ctl.book.current)
        self.assertNotEqual(self.station.m.phase, 'PARKED')
        if self.station.m.phase == 'HOLDING':
            self.run_console('상태')
            self.assertIn('차량 정차 미확인', self.output.getvalue())
            self.assertNotIn('차량 MOVING', self.output.getvalue())

    def test_stale_hold_cannot_cancel_a_different_scoped_trip(self):
        scope = dict(robot_session=self.ctl.session, map_id=console.MAP,
                     order_id=SESSION + '-transit', seq=1)
        for altered in (dict(robot_session='4' * 16), dict(map_id='mat_ssafy_v2@v0'),
                        dict(order_id='0123456789abcdef-transit'), dict(seq=2)):
            self.pending.append(dict(scope, **altered))
        self.dispatch()
        self.assertFalse(self.ctl._route_hold)

    def test_expired_or_superseded_record_has_no_authority(self):
        previous = self.station.status_snapshot()
        self.tick()
        self.assertIsNone(console.readiness(previous)[0])
        self.assertIsNotNone(console.readiness(self.station.status_snapshot())[0])
        self.now += .5
        self.run_console('이동 N03', '현장 확인')
        self.assertFalse(self.posts)

    def test_broken_selector_never_falls_back_to_past_work(self):
        old = self.parent / 'west-station'
        shutil.copytree(self.folder, old)
        for selection in ({'session': 'f' * 16}, {'session': '..'}, {'session': SESSION, 'extra': 1}):
            with self.subTest(selection=selection):
                self.selector.write_text(json.dumps(selection))
                self.run_console('이동 N03', '현장 확인', ticket=True)
                self.assertFalse(self.posts)
                self.assertFalse((old / console.MARK).exists())

    def test_selector_change_during_confirmation_cancels_both_orders(self):
        other = 'f' * 16
        replacement = self.parent / ('station-' + other)
        shutil.copytree(self.folder, replacement)
        config = dict(self.station.config, session=other)
        (replacement / 'session.json').write_text(json.dumps(config))

        def answer(prompt):
            if '현장 확인' in prompt:
                self.selector.write_text(json.dumps(dict(session=other)))
                return '현장 확인'
            return next(inputs)

        inputs = iter(('이동 N03', '종료'))
        with patch('builtins.input', side_effect=answer):
            self.assertEqual(console.main([TICKET]), 0)
        self.assertIn('이동을 취소했습니다', self.output.getvalue())
        self.assertFalse(self.posts)
        for folder in (self.folder, replacement):
            self.assertFalse((folder / console.MARK).exists())

    def test_old_submission_cannot_authorize_or_block_a_different_selected_session(self):
        old = self.parent / 'west-station'
        shutil.copytree(self.folder, old)
        (old / 'submitted.json').write_text('{}')
        (old / console.MARK).write_text('previous attempt')
        self.dispatch()
        self.assertEqual((old / console.MARK).read_text(), 'previous attempt')
        self.assertTrue((self.folder / console.MARK).exists())

    def test_legacy_west_without_selector_uses_its_own_session(self):
        with tempfile.TemporaryDirectory() as other:
            root = Path(other).resolve()
            parent = root / ('transit-' + TICKET)
            dest = parent / 'west-station'
            shutil.copytree(self.folder, dest)
            shutil.copyfile(self.parent / 'west-session.json', parent / 'west-session.json')
            with patch.object(console, 'ROOT', root):
                match, _ = console.readiness(self.station.status_snapshot())
                self.assertEqual(match[:3], (dest, dest, SESSION))


if __name__ == '__main__':
    unittest.main()
