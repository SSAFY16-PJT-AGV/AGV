"""Recorded state/observation sequences. No connections or motion commands."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from server.charge_trip import ChargeService, MAP


class PersistentHoldTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        (folder / 'session.json').write_text('{"stops":["N05"]}', encoding='utf8')
        svc = self.service = ChargeService(folder, 'e19c765f935998d0')
        svc.persistent = svc.link = True
        svc.started = 0.
        svc.broker, svc.client = Mock(), Mock()
        svc.broker.poll.return_value = None
        svc.client.publish.return_value.rc = 0
        svc.receive('conn', 'online', 0.)
        start = dict(robot_session='e311d46a02034647', map_id=MAP, ts=0.,
                     last_node='N01', status='IDLE', seq=None, error=None, rejected=None,
                     carrying=None, task=None, edge=None, next_node=None, progress=None,
                     pose=dict(x=466., y=148., th=.6, src='node'), obs_id=0, hold_ready=True,
                     order_id=None, released_until=None)
        svc.receive('state', start, 0.)
        self.m = svc.m
        order = svc.m.start('이동', .1)
        self.scope = {key: order[key] for key in ('order_id', 'seq', 'map_id')}
        self.scope['robot_session'] = start['robot_session']
        self.state = dict(start, **self.scope)
        self.state.update(status='MOVING', released_until=order['released_until'], pose=None)

    def report(self, t, **fields):
        self.service.receive('state', dict(self.state, ts=t, **fields), t)

    def obs(self, i, kind, **fields):
        self.service.receive('obs', dict(self.scope, obs_id=i, type=kind, **fields), float(i))

    def assert_held(self):
        svc = self.service
        self.assertTrue(svc.link)
        svc.broker.terminate.assert_not_called()
        self.assertEqual(self.m.phase, 'HOLDING')
        self.assertFalse(self.m.stops)
        self.assertIsNone(self.m.waiting)
        self.assertIsNone(self.m.replan)
        svc.client.publish.assert_called_once()
        args, kwargs = svc.client.publish.call_args
        self.assertEqual((args[0], json.loads(args[1])), (svc.base+'hold', self.scope))
        self.assertEqual(kwargs, dict(qos=1, retain=False))

    def test_field037_duplicate_patch_and_reverse_hypothesis_wait_for_stop(self):
        self.obs(1, 'split', cmd='left', tracked='left', remaining='left', overlap=False)
        self.assertEqual(self.m.frame(1.)['last_confirmed']['node'], 'N01')
        self.obs(2, 'patch', color='purple')
        self.obs(3, 'patch', color='purple')
        self.assertEqual(self.m.evidence.location, ('N04', 'E3'))
        conflict = dict(obs_id=3, last_node='N04', edge=['N04','J03'], next_node='J03', dir='rev')
        self.report(3., **conflict)
        self.report(3.1, **conflict)
        self.assert_held()
        self.assertEqual(self.m.frame(3.1)['last_confirmed'], dict(node='N04', entry='E3'))
        self.assertEqual(self.m.reason, 'route_conflict')
        self.assertIsNone(self.m.frame(3.1)['robots'][0]['position'])
        self.report(3.2, **conflict, status='ERROR', error='nav_off_route')
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertEqual(self.m.reason, 'route_conflict')
        self.assertEqual(self.m.route_check['verdict'], 'verified')
        self.assertIsNone(self.m.replan)
        self.report(3.3, obs_id=3, last_node='N04', status='ERROR', error='nav_off_route',
                    pose=dict(x=1256., y=148., th=2., src='node'))
        self.assertEqual(self.m.phase, 'REPLAN')
        self.assertEqual(self.m.held_at, ('N04', 'E3'))
        self.assertFalse(self.m.replan['authorized'])
        self.assertEqual(self.service.client.publish.call_count, 1)

    def test_line_loss_reports_last_confirmation_without_guessing_pose(self):
        self.obs(1, 'patch', color='purple')
        self.report(1.1, obs_id=1, status='ERROR', error='line_lost',
                    edge=['N04','N05'], last_node='N04', next_node='N05', dir='fwd')
        packet = self.m.frame(1.2)
        self.assertEqual(packet['last_confirmed'], dict(node='N04', entry='E3'))
        self.assertEqual(self.m.phase,'LOCATING')
        self.assertIsNone(packet['robots'][0]['position'])
        self.assertIsNone(self.m.replan)
        self.assertTrue(self.service.link)

    def test_field034_line_error_does_not_disconnect_or_authorize_release(self):
        self.report(1., status='ERROR', error='line_lost', last_node='D07',
                    edge=['N01','J02'], next_node='J02', obs_id=4)
        self.assertEqual((self.m.phase, self.m.reason), ('LOCATING', 'line_lost'))
        self.assertIsNone(self.m.frame(1.)['robots'][0]['node'])
        self.report(2., status='IDLE', last_node='N05', obs_id=4)
        self.service.tick(100.)
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertTrue(self.service.link)
        self.assertIsNone(self.m.replan)
        self.service.client.publish.assert_not_called()

    def test_unresolved_patch_with_paired_state_holds_without_inventing_position(self):
        self.report(1., obs_id=1)
        self.obs(1, 'patch', color='yellow')
        self.assertEqual(self.m.route_check['verdict'], 'unresolved')
        self.assert_held()

    def test_invalid_message_never_supplies_scope_for_hold(self):
        self.report(1., order_id='other', seq=2)
        self.assert_held()
        self.assertEqual(self.m.received, 0.)

    def test_operator_hold_does_not_disconnect_or_assume_stop(self):
        self.service.request_hold('operator stop')
        self.service.request_hold('operator stop')
        self.report(1., obs_id=0)
        self.assert_held()
        self.assertEqual(self.m.frame(1.)['robots'][0]['status'], 'MOVING')
        self.report(1.1, status='ERROR', error='nav_off_route')
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertEqual(self.m.reason, 'operator stop')
        self.assertTrue(self.service.link)

    def test_moving_after_confirmed_stop_withdraws_proposal_and_requests_hold(self):
        self.obs(1, 'patch', color='purple')
        self.report(1.1, status='ERROR', error='nav_off_route', obs_id=1, last_node='N04',
                    pose=dict(x=1256., y=148., th=2., src='node'))
        self.assertEqual(self.m.phase, 'REPLAN')
        self.report(1.2, obs_id=1, last_node='N04')
        self.assert_held()
        self.assertIsNone(self.m.held_at)

    def test_hold_transport_failure_uses_receiver_disconnect_interlock(self):
        self.service.client.publish.return_value.rc = 4
        self.service.request_hold('operator stop')
        self.assertEqual(self.m.phase, 'STOP')
        self.assertFalse(self.service.link)
        self.assertTrue(self.service.running)
        self.service.broker.terminate.assert_called_once()

    def test_stale_report_cannot_acknowledge_hold_or_end_supervision(self):
        self.report(2., obs_id=0)
        self.service.request_hold('operator stop')
        self.report(1., status='ERROR', error='nav_off_route')
        self.assert_held()
        self.assertEqual(self.m.received, 2.)

    def test_deadline_revokes_stop_proofs_but_not_broker(self):
        svc = self.service
        svc.watchers['twin'] = 91.
        self.m.waiting = self.m.stops[1] = 89.
        svc.tick(91.)
        svc.tick(92.)
        self.assert_held()
        self.assertEqual(self.m.reason, 'trip deadline')
        (svc.folder/'STOP').touch()
        svc.tick(92.1)
        self.assertEqual(self.m.phase, 'STOP')
        svc.broker.terminate.assert_called_once()

    def test_editor_loss_without_stop_keeps_broker_and_blocks_future_orders(self):
        self.service.tick(.5)
        self.assert_held()
        self.service.watchers['twin'] = .6
        self.service.tick(.6)
        self.assert_held()
