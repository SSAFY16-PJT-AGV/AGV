"""Direct ASGI requests and team station journals. No sockets or processes."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid

from fastapi import HTTPException, Request

from agv import robotcfg
from agv.link import FakeLink, LinkController
from agv.link.observations import RouteObservations
from agv.nav import Navigator
from agv.nav.navigator import ConfirmedWestStart
from agv.runner import ExploreRunner
from agv.spur_start import SpurNavigator
from field02 import operator_console as operator
from server import field_console as api
from server.charge_trip import RAW, plan_trip
from server.field_station import FieldStation


SECRET = 'web-test_' * 5
LOCAL = 'a' * 64
SESSION = '1' * 16
PREPARE = {'confirmed': True}
PLAN = dict(origin='N06', entry='E6', destination='N03', confirmed=True)
MOVE = dict(command='이동 N03', confirmed=True)
STOP = dict(command='정지', confirmed=True)


class Bridge:
    def __init__(self):
        self.state = 'standby'
        self.rows = []

    def status(self):
        return dict(state=self.state, message='수신기 대기', private=SECRET)

    def log(self, kind, message):
        self.rows.append(dict(ts='2026-12-23T15:02:00', kind=kind, message=message,
                              session=SESSION, ignored=LOCAL))

    def history(self):
        return self.rows

    def prepare(self, origin, entry, destination):
        self.selection = origin, entry, destination
        self.state = 'verifying'

    def reconnect(self):
        self.state = 'connecting'


class FieldConsoleTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'subprocess.Popen'):
            self.enterContext(patch(target, side_effect=AssertionError('offline tests only')))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('AGV_OBSERVATION_API_TOKEN', None)
        self.now = 12.
        clock = NS(monotonic=lambda: self.now, time=lambda: 1700000000. + self.now)
        for module in (api, operator, 'server.field_station', 'server.empty_trip', 'agv.nav.navigator'):
            if isinstance(module, str):
                self.enterContext(patch(module + '.time', clock))
            else:
                self.enterContext(patch.object(module, 'time', clock))
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(operator, 'ROOT', root))
        self.bind()

    def bind(self):
        self.parent = operator.ROOT / ('transit-' + uuid.uuid4().hex)
        self.folder = self.parent / ('station-' + SESSION)
        self.folder.mkdir(parents=True)
        self.select(SESSION)
        cfg = dict(slot='02', robot_id='physical-2', editor_port=8790, port=28949, session=SESSION)
        (self.folder / 'session.json').write_text(json.dumps(cfg))
        (self.folder / 'local.key').write_text(LOCAL)
        self.svc = FieldStation(self.folder, SESSION, choose=True, slot='02')
        self.svc.config = cfg
        self.svc.link = True
        self.svc.watchers[1] = self.now
        self.svc.client = Mock()
        self.svc.client.publish.return_value = NS(rc=0)
        self.bridge, self.viewer = Bridge(), True
        self.web = api.FieldConsole(SECRET, self.bridge, viewer_ready=lambda: self.viewer)
        self.app = NS(state=NS(field_console=self.web, field_station=self.svc))

    def select(self, session):
        (self.parent / 'active-station.json').write_text(json.dumps({'session': session}))

    def receiver(self):
        self.svc.watchers[1] = self.now
        self.svc.receive('conn', 'online', self.now)
        proof = ConfirmedWestStart('physical-2', 'N06', 'E6', uuid.uuid4().hex, 'b' * 64,
                                   True, True, True, self.now)
        nav = Navigator.from_confirmed_start(self.svc.m.map, proof)
        link = FakeLink('physical-2')
        link.hold_ready = True
        link.publish_observation = Mock(return_value=True)
        runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                               explorer=nav, robot_id='physical-2')
        self.ctl = LinkController(link, nav, RAW, start_node='N06')
        self.ctl.attach(runner)
        self.svc.receive('state', self.ctl.state(self.now), self.now)
        self.bridge.state = 'ready'
        self.assertEqual(self.svc.m.origin, ('N06', 'E6'))

    def mapped_report(self, node, entry, **changes):
        """Synthetic wire data exercises the PC contract only, without a camera or motors."""
        m = self.svc.m
        x, y = m.geom.nodes[node]
        pose = dict(x=x, y=y, th=round(m.geom.heading_at_end(entry), 1), src='node')
        data = dict(status='IDLE', last_node=node, pose=pose, robot_id='physical-2',
                    dir='rev' if entry.endswith('~r') else 'fwd', robot_session='a' * 16,
                    map_id=operator.MAP, ts=self.now, hold_ready=True, obs_id=0,
                    edge=None, next_node=None, progress=None, order_id=None, seq=None,
                    released_until=None, error=None, rejected=None, task=None, carrying=None)
        self.svc.receive('conn', 'online', self.now)
        self.svc.receive('state', dict(data, **changes), self.now)
        self.bridge.state = 'ready'

    def call(self, name='state', data=None, *, code=200, host=api.HOST, client='127.0.0.1',
             origin='default', secret=SECRET, content='application/json', extra=()):
        method = 'GET' if name == 'state' else 'POST'
        if origin == 'default':
            origin = None if method == 'GET' else api.ORIGIN
        headers = [('host', host), ('x-field-session', secret), ('origin', origin)]
        if method == 'POST':
            headers.append(('content-type', content))
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()

        async def receive():
            return dict(type='http.request', more_body=False, body=raw)

        request = Request(dict(type='http', app=self.app, client=(client, 1234),
                               method=method, path='/control/drive/' + name, scheme='http',
                               headers=[(k.encode(), v.encode()) for k, v in headers + list(extra)
                                        if v is not None]), receive)
        try:
            if method == 'GET':
                response = api.state(request)
            else:
                task = getattr(api, name)(request)
                try:
                    task.send(None)
                except StopIteration as result:
                    response = result.value
                else:
                    self.fail('unexpected I/O')
                finally:
                    task.close()
        except HTTPException as exc:
            self.assertEqual(code, exc.status_code, exc.detail)
            self.assertNotIn(SECRET, exc.detail)
            self.assertNotIn(LOCAL, exc.detail)
            return None
        self.assertEqual(response.status_code, code)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertNotIn(SECRET.encode(), response.body)
        self.assertNotIn(LOCAL.encode(), response.body)
        return json.loads(response.body)

    def test_logged_web_connection_requires_session_and_is_not_a_drive(self):
        self.call(code=403, secret=None)
        self.call(code=403, secret=LOCAL)
        self.assertEqual(self.bridge.history(), [])
        for _ in range(2):
            state = self.call()
            self.assertEqual([row['kind'] for row in state['history']], ['web'])
            self.assertFalse(state['sent'])
            self.assertFalse(state['allow_move'])
        self.svc.client.publish.assert_not_called()

    def test_real_station_single_release_and_hold_even_with_stale_view(self):
        self.assertEqual({r.path for r in api.router.routes},
                         {'/control/drive/' + n for n in ('state', 'plan', 'prepare', 'command', 'reconnect','next')})
        initial = self.call()
        self.assertEqual((initial['phase'], initial['allow_plan'], initial['allow_prepare'], initial['allow_move']),
                         ('WAIT', True, False, False))
        self.assertIsNone(initial['origin'])
        self.assertEqual(initial['route'], [])
        self.call('prepare', PREPARE, code=409)
        self.assertTrue(self.call('plan', PLAN)['allow_prepare'])
        self.assertEqual(self.call('prepare', PREPARE)['bridge']['state'], 'verifying')
        self.call('prepare', PREPARE, code=409)
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()
        self.receiver()
        self.assertTrue(self.call()['allow_move'])
        state = self.call('command', MOVE)
        order = plan_trip(SESSION, 'N06', 'E6', ['N03'])[1]
        self.assertEqual((state['phase'], state['order'], state['sent']), ('TO_N03', order, True))
        self.assertEqual(state['history'][-1]['kind'], 'move')
        self.assertFalse(state['allow_move'])
        self.assertTrue((self.folder / operator.MARK).is_file())
        self.assertEqual(json.loads(self.svc.client.publish.call_args.args[1]), order)
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_called_once()
        self.viewer = False
        self.now += 2.
        self.bridge.status = Mock(side_effect=ValueError(SECRET))
        self.bridge.log = Mock(side_effect=RuntimeError(LOCAL))
        self.assertEqual(self.call('command', STOP)['phase'], 'HOLDING')
        topic, message = self.svc.client.publish.call_args.args
        self.assertEqual(topic, 'agv/physical-2/hold')
        self.assertEqual(json.loads(message)['robot_session'], self.ctl.session)

    def test_disabled_profile_and_direct_loopback_only(self):
        for kw in (dict(client='192.0.2.1'), dict(client='::1'), dict(host='localhost:8790'),
                   dict(host='127.0.0.1:8788'), dict(secret=None), dict(secret=LOCAL),
                   dict(origin='http://localhost:8790'), dict(extra=[('x-forwarded-for', '127.0.0.1')]),
                   dict(extra=[('x-field-session', SECRET)])):
            self.call(code=403, **kw)
        self.svc.config['slot'] = '01'
        self.call(code=404)
        self.svc.config['slot'] = '02'
        self.app.state.field_console = None
        self.call('command', STOP, code=404)
        self.svc.client.publish.assert_not_called()

    def test_all_map_headings_and_goals_publish_just_the_previewed_empty_release(self):
        nodes = [f'N{i:02d}' for i in range(1, 9)]
        graph = self.svc.m.map
        origins = [r for r in self.call()['origins'] if r['node'] != 'D08']
        self.assertEqual(len(origins), 16)
        self.assertEqual({(r['node'], r['entry'], r['from_node']) for r in origins},
                         {(node, eid, graph.edges[eid]['from']) for node in nodes
                          for eid in graph.edges_into(node)})
        total = 0
        for item in origins:
            node, entry = item['node'], item['entry']
            for destination in nodes:
                if destination == node:
                    continue
                with self.subTest(node=node, entry=entry, destination=destination):
                    self.bind()
                    selected = dict(PLAN, origin=node, entry=entry, destination=destination)
                    state = self.call('plan', selected)
                    expected = plan_trip(SESSION, node, entry, [destination])[1]
                    self.assertEqual(state['route'], expected['nodes'])
                    self.assertTrue(all(n.startswith(('J', 'N')) for n in state['route']))
                    self.assertTrue(state['allow_prepare'])
                    self.assertFalse(state['allow_move'])
                    self.assertFalse(self.call('prepare', PREPARE)['allow_plan'])
                    self.assertEqual(self.bridge.selection, (node, entry, destination))
                    self.assertEqual(self.bridge.planned_route, tuple(expected['nodes']))
                    self.svc.client.publish.assert_not_called()
                    self.mapped_report(node, entry)
                    self.assertEqual(self.svc.m.origin, (node, entry))
                    response = self.call('command', dict(MOVE, command='이동 ' + destination))
                    self.assertEqual(response['order'], expected)
                    self.assertFalse(response['allow_move'] or response['allow_plan'])
                    self.svc.client.publish.assert_called_once()
                    topic, payload = self.svc.client.publish.call_args.args
                    self.assertEqual(topic, 'agv/physical-2/order')
                    self.assertEqual(json.loads(payload), expected)
                    total += 1
        self.assertEqual(total, 112)

    def spur_report(self, **changes):
        self.svc.receive('conn', 'online', self.now)
        nav = SpurNavigator(self.svc.m.map, 'D08')
        link = FakeLink('physical-2')
        link.hold_ready = True
        link.publish_observation = Mock(return_value=True)
        runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                               explorer=nav, robot_id='physical-2')
        self.ctl = LinkController(link, nav, RAW, start_node='D08')
        self.ctl.attach(runner)
        state = self.ctl.state(self.now)
        self.assertIsNone(state['dir'])
        self.assertEqual(state['pose']['src'], 'start')
        self.svc.receive('state', dict(state, **changes), self.now)
        self.bridge.state = 'ready'

    def test_inward_d08_requires_two_confirmations_and_one_empty_release(self):
        entry = self.svc.m.map.entry_at('D08')['id']
        selected = dict(PLAN, origin='D08', entry=entry)
        self.assertEqual([r for r in self.call()['origins'] if r['node'].startswith('D')],
                         [dict(node='D08', entry=entry, from_node='N08')])
        path = ['D08', 'N08', 'N06', 'J06', 'J07', 'N03']
        self.assertEqual(self.call('plan', selected)['route'], path)
        self.call('command', MOVE, code=409)
        self.assertFalse(self.call('prepare', PREPARE)['allow_move'])
        self.assertEqual(self.bridge.selection, ('D08', entry, 'N03'))
        self.assertEqual(self.bridge.planned_route, tuple(path))
        self.call('command', MOVE, code=409)
        self.spur_report()
        self.assertTrue(self.call()['allow_move'])
        self.call('command', dict(MOVE, command='이동 N06'), code=409)
        with self.assertRaises(ValueError):
            self.svc.submit('이동 N06')
        self.svc.client.publish.assert_not_called()
        expected = plan_trip(SESSION, 'D08', entry, ['N03'])[1]
        self.assertEqual(expected['action_at_end'], {'type': 'none'})
        self.assertEqual(self.call('command', MOVE)['order'], expected)
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_called_once()
        topic, payload = self.svc.client.publish.call_args.args
        self.assertEqual(topic, 'agv/physical-2/order')
        self.assertEqual(json.loads(payload), expected)
        # The camera first sees N08 from the stem. A pivot alone is not an
        # arrival or evidence of the exit taken. The next patch confirms it.
        self.ctl.nav.set_route(path, release='N03')
        observations = RouteObservations()
        observations.turn('spur_out', self.ctl.nav.departure.side)
        observations.patch(self.svc.m.map.nodes['N06']['color'])
        for number, fields in enumerate(observations.drain(), 1):
            msg = dict(fields, obs_id=number, seq=1, robot_session=self.ctl.session,
                       map_id=expected['map_id'], order_id=expected['order_id'])
            self.svc.receive('obs', msg, self.now)
            self.assertEqual(self.svc.m.evidence.last_id, number)
            self.assertEqual(self.svc.m.phase, 'TO_N03')
            self.assertFalse(self.svc.m.evidence.conflict)
        self.assertEqual(self.svc.m.route_check['patch'], 'N06')
        self.assertEqual(self.svc.m.route_check['verdict'], 'verified')
        self.assertEqual(self.call('command', STOP)['phase'], 'HOLDING')

    def test_inward_d08_rejects_unverified_departure_or_goal(self):
        entry = self.svc.m.map.entry_at('D08')['id']
        selected = dict(PLAN, origin='D08', entry=entry)
        for node in ('N01','N02','N04','N05','N06','N07','N08','D08'):
            self.call('plan', dict(selected, destination=node), code=400)
        self.call('plan', dict(selected, entry=entry + '~r'), code=400)
        self.assertFalse(self.call()['allow_prepare'])
        pose = api._pose(self.svc.m, 'D08', entry)
        for changes in (dict(dir='fwd'), dict(pose=dict(pose, src='node')),
                        dict(hold_ready=False), dict(obs_id=1), dict(pose=dict(pose, th=0.))):
            with self.subTest(changes=changes):
                self.bind()
                self.call('plan', selected)
                self.call('prepare', PREPARE)
                self.spur_report(**changes)
                self.assertFalse(self.call()['allow_move'])
                self.call('command', MOVE, code=409)
                self.svc.client.publish.assert_not_called()

    def test_reject_unconfirmed_invalid_spur_and_same_destination(self):
        for changes in (dict(confirmed=1), dict(origin='D06'), dict(entry='E7'),
                        dict(destination='J06'), dict(destination='N06'), dict(destination='D03'),
                        dict(origin='N02'), dict(destination='N9'), dict(entry=None),
                        dict(destination=['N03']), dict(origin=123), dict(route=['N06', 'N03'])):
            self.call('plan', dict(PLAN, **changes), code=400)
        self.assertFalse(self.call()['allow_prepare'])
        self.viewer = False
        self.call('plan', PLAN, code=409)
        self.viewer = True
        self.svc.m.last_confirmed = ('N03', 'E9')
        self.call('plan', PLAN, code=409)
        self.call('plan', dict(PLAN, origin='N03', entry='E10~r', destination='N01'), code=409)
        self.call('plan', dict(PLAN, origin='N03', entry='E9', destination='N01'))
        self.svc.m.last_confirmed = ('N06', 'E6')
        self.call('prepare', PREPARE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_wrong_receiver_heading_position_or_hold_proof_never_moves(self):
        for node, entry, changes in (('N06', 'E7~r', {}), ('N03', 'E9', {}),
                                     ('N06', 'E6', dict(dir='rev')),
                                     ('N06', 'E6', dict(hold_ready=False)),
                                     ('N06', 'E6', dict(obs_id=1)),
                                     ('N06', 'E6', dict(pose=dict(x=1493., y=868., th=-178.9, src='start')))):
            with self.subTest(node=node, entry=entry, changes=changes):
                self.bind()
                self.call('plan', PLAN)
                self.call('prepare', PREPARE)
                self.mapped_report(node, entry, **changes)
                self.assertFalse(self.call()['allow_move'])
                self.call('command', MOVE, code=409)
                self.svc.client.publish.assert_not_called()

    def test_plan_is_locked_by_prepare_and_rechecked_before_submit(self):
        alternative = dict(PLAN, destination='N02')
        self.call('plan', alternative)
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.call('plan', alternative, code=409)
        self.receiver()
        self.call('command', dict(MOVE, command='이동 N02'), code=409)
        saved = self.bridge.planned_route
        self.bridge.planned_route = ('N06', 'N03')
        self.call('command', MOVE, code=409)
        self.bridge.planned_route = saved
        bad = plan_trip(SESSION, 'N06', 'E6', ['N03'])
        bad[1]['nodes'] = ['N06', 'N03']
        with patch.object(api.charge_trip, 'plan_trip', return_value=bad):
            self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()
        self.assertFalse((self.folder / operator.MARK).exists())

    def test_no_unconfirmed_unknown_or_duplicate_commands(self):
        for name in ('plan', 'prepare', 'reconnect', 'command'):
            for kw in (dict(origin=None), dict(origin='null'), dict(content='text/plain'),
                       dict(secret=None), dict(extra=[('content-type', 'application/json')])):
                self.call(name, STOP if name == 'command' else PREPARE, code=403, **kw)
        for data in (dict(command='이동 N09', confirmed=True), dict(command='초기화', confirmed=True),
                     dict(MOVE, confirmed=1), dict(MOVE, token=SECRET), {'command': '정지'},
                     b'{"command":"a","command":"b","confirmed":true}', b'not JSON'):
            self.call('command', data, code=400)
        self.call('prepare', dict(confirmed=False), code=400)
        self.svc.client.publish.assert_not_called()

    def test_prepare_needs_standby_wait_and_fresh_supervision(self):
        self.call('plan', PLAN)
        self.viewer = False
        self.call('prepare', PREPARE, code=409)
        self.viewer = True
        self.now += 1.
        self.call('prepare', PREPARE, code=409)
        self.svc.watchers[1] = self.now
        self.bridge.state = 'connecting'
        self.call('prepare', PREPARE, code=409)
        self.bridge.state = 'standby'
        self.receiver()
        self.call('prepare', PREPARE, code=409)
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_real_fresh_receiver_alone_cannot_revive_expired_window(self):
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.now += 60.
        self.receiver()
        state = self.call()
        self.assertTrue(state['fresh'])
        self.assertEqual((state['remaining_s'], state['allow_move']), (0, False))
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_readiness_pin_timeout_and_stop_revoke_move(self):
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.receiver()
        self.select('f' * 16)
        self.call('command', MOVE, code=409)
        self.select(SESSION)
        self.viewer = False
        self.call('command', MOVE, code=409)
        self.viewer = True
        self.now += .5
        self.call('command', MOVE, code=409)
        self.svc.receive('state', self.ctl.state(self.now), self.now)
        self.call('command', STOP)
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_shared_attempt_marker_blocks_competing_console(self):
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.receiver()
        (self.folder / operator.MARK).touch()
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_station_binding_and_prepare_window_are_not_transferable(self):
        self.call('plan', PLAN)
        self.bridge.session = 'b' * 16
        self.call('prepare', PREPARE, code=409)
        self.bridge.session = SESSION
        self.bridge.folder = self.folder
        self.bridge.station = self.svc
        self.call('prepare', PREPARE)
        self.receiver()
        self.assertTrue(self.call()['allow_move'])
        self.bridge.session = 'b' * 16
        self.call('command', MOVE, code=409)
        self.bridge.session = SESSION
        self.call('command', STOP)
        self.assertTrue(self.call()['fresh'])
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_failed_publish_is_not_retried(self):
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.receiver()
        self.svc.submit = Mock(side_effect=ValueError(SECRET))
        self.call('command', MOVE, code=409)
        self.call('command', MOVE, code=409)
        self.svc.submit.assert_called_once_with('이동 N03')
        self.assertTrue((self.folder / operator.MARK).is_file())

    def test_unexpected_station_ack_requests_hold_and_blocks_another_release(self):
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.receiver()
        submit = self.svc.submit

        def wrong_reply(command):
            return dict(submit(command), released_until='N02')

        self.svc.submit = wrong_reply
        self.call('command', MOVE, code=409)
        self.assertEqual(self.call()['phase'], 'HOLDING')
        self.call('command', MOVE, code=409)
        self.assertEqual([c.args[0] for c in self.svc.client.publish.call_args_list],
                         ['agv/physical-2/order', 'agv/physical-2/hold'])

    def test_viewer_disappears_during_audit(self):
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.receiver()
        self.bridge.log = lambda *args: setattr(self, 'viewer', False)
        self.call('command', MOVE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_reconnect_only_before_arming_does_not_prepare(self):
        self.call('reconnect', PREPARE, code=409)
        self.bridge.state = 'error'
        self.bridge.armed = True
        self.call('reconnect', PREPARE, code=409)
        self.bridge.armed = False
        self.viewer = False
        self.call('reconnect', PREPARE, code=409)
        self.viewer = True
        self.assertTrue(self.call()['allow_reconnect'])
        self.assertEqual(self.call('reconnect', PREPARE)['bridge']['state'], 'connecting')
        self.assertEqual(self.call()['remaining_s'], 0)
        self.bridge.state = 'standby'
        self.call('plan', PLAN)
        self.call('prepare', PREPARE)
        self.bridge.state = 'error'
        self.call('reconnect', PREPARE, code=409)
        self.svc.client.publish.assert_not_called()

    def test_bridge_text_and_failures_are_redacted(self):
        self.bridge.log('error', SECRET + ' ' + LOCAL)
        self.bridge.status = lambda: dict(state='standby', message=LOCAL + ' ' + SECRET)
        self.call()
        self.call('plan', PLAN)
        self.bridge.prepare = Mock(side_effect=ValueError(LOCAL))
        self.call('prepare', PREPARE, code=409)
        self.assertFalse(self.call()['allow_move'])


if __name__ == '__main__':
    unittest.main()
