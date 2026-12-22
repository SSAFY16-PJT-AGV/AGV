"""019 camera observations and MQTT stop. No network, hardware or simulated driving."""
import unittest

from server.charge_trip import ChargeMission, MAP


class RouteEvidenceTests(unittest.TestCase):
    def setUp(self):
        # Begin at the last confirmed stop of 019. The original vehicle reported
        # the first heading hypothesis at N04, not the edge it actually entered.
        self.m = ChargeMission('8070ab80f3766b0d', ['N02'])
        self.m.receiver_connection(True, 0)
        origin = dict(robot_session='eee78efc08cc42e5', map_id=MAP, ts=1517180495.534,
                      last_node='N01', status='IDLE', seq=None, error=None, rejected=None,
                      carrying=None, task=None, edge=None, next_node=None, progress=None,
                      pose=dict(x=466., y=148., th=.6, src='node'),
                      order_id=None, released_until=None)
        self.m.telemetry('state', origin, 0.)
        order = self.m.start('이동', .1)
        self.scope = {key: order[key] for key in ('order_id', 'seq', 'map_id')}
        self.scope['robot_session'] = origin['robot_session']
        self.hold = dict(origin, **self.scope)
        self.hold.update(ts=1517180513.497, released_until='N02', status='ERROR',
                         error='nav_off_route', last_node='N04', dir='rev',
                         pose=dict(x=1256., y=148., th=178., src='node'))

    def obs(self, i, observation, **fields):
        self.m.telemetry('obs', dict(self.scope, obs_id=i, type=observation, **fields), i)

    def test_field019_overlap_then_wrong_branch_then_actual_patch(self):
        m = self.m
        self.obs(1, 'split', cmd='right', tracked='right', remaining='left', overlap=True)
        self.assertEqual(m.route_check['verdict'], 'unresolved')
        self.obs(2, 'split', cmd='left', tracked='left', remaining='left', overlap=False)
        self.assertEqual(m.route_check['expected'], 'right')
        self.assertEqual(m.route_check['observed'], 'left')
        self.assertEqual(m.route_check['verdict'], 'mismatch_pending_patch')
        self.assertIsNone(m.replan)
        self.obs(3, 'patch', color='purple')
        self.assertEqual(m.route_check['verdict'], 'off_route')
        m.telemetry('state', self.hold, 18.)
        self.assertEqual(m.phase, 'REPLAN')
        self.assertEqual(m.replan['entry'], 'E3')
        self.assertEqual(m.replan['nodes'], ['N04','J03','J02','N01','N07','N02'])
        self.assertTrue(m.replan['uturn'])
        self.assertEqual(m.order['nodes'][0], 'N01')
        self.assertFalse(m.stops)
        self.assertIsNone(m.waiting)
        row = m.frame(18.)['robots'][0]
        self.assertEqual((row['node'], row['link'], row['plan']), ('N04','ONLINE',[]))
        self.assertNotEqual(row['position']['yaw'], 178.)
        self.assertIsNone(m.frame(20.)['robots'][0]['position'])

    def test_missing_observations_cannot_prove_direction(self):
        self.m.telemetry('state', self.hold, 18.)
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertIsNone(self.m.replan)
        self.assertIsNone(self.m.frame(18.)['robots'][0]['position'])
        received = self.m.received
        self.obs(1, 'patch', color='purple')
        self.assertEqual(self.m.phase, 'REPLAN')
        self.assertEqual(self.m.received, received)

    def test_command_does_not_prove_branch_and_duplicate_cannot_reverse_verdict(self):
        self.obs(1, 'split', cmd='right', tracked=None, remaining=None, overlap=False)
        self.assertEqual(self.m.route_check['verdict'], 'unresolved')
        self.obs(2, 'split', cmd='right', tracked='right', remaining='right', overlap=False)
        self.assertEqual(self.m.route_check['verdict'], 'match_pending_patch')
        self.obs(3, 'patch', color='red')
        self.obs(2, 'patch', color='purple')
        self.assertEqual(self.m.route_check['verdict'], 'verified')
        self.assertEqual(self.m.route_check['patch'], 'N03')
        self.assertIsNone(self.m.waiting)
        self.assertIsNone(self.m.replan)

    def test_wrong_or_ambiguous_evidence_cannot_make_a_plan(self):
        self.obs(1, 'patch', color='blue')
        self.m.telemetry('state', self.hold, 18.)
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertIsNone(self.m.replan)
        self.assertIsNone(self.m.frame(18.)['robots'][0]['node'])

    def test_ordered_arrival_must_agree_with_camera(self):
        self.obs(1, 'patch', color='purple')
        stale = dict(self.hold, status='IDLE', error=None, last_node='N02', dir='fwd',
                     obs_id=1, pose=dict(src='node', x=343., y=868., th=-179.5))
        self.m.telemetry('state', stale, 18.)
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertIsNone(self.m.waiting)
        self.assertIsNone(self.m.replan)

    def test_other_road_estimate_alone_does_not_request_hold_but_wrong_patch_does(self):
        m = self.m
        x, y, th = m.geom.along('E2', .5)
        moving = dict(self.hold, status='MOVING', error=None, last_node='J02',
                      next_node='J03', dir='fwd', edge=['J02','J03'], progress=.5,
                      pose=dict(x=round(x,1), y=round(y,1), th=round(th,1), src='interp'), obs_id=1)
        m.telemetry('state', moving, 18.)
        self.assertEqual(m.phase, 'TO_N02')
        self.assertEqual(m.frame(18.)['robots'][0]['node'], 'N01')
        self.assertTrue(m.online)
        self.assertIsNone(m.replan)
        self.obs(1, 'patch', color='purple')
        self.assertEqual(m.phase, 'HOLDING')
        m.telemetry('state', dict(self.hold, ts=self.hold['ts']+1, obs_id=1), 19.)
        self.assertEqual(m.phase, 'REPLAN')

    def test_camera_wrong_split_overrides_apparently_correct_interpolation(self):
        self.obs(1, 'split', cmd='right', tracked='left', remaining='left', overlap=False)
        moving = dict(self.hold, status='MOVING', error=None, last_node='J02',
                      next_node='J07', dir='fwd', edge=['J02','J07'], progress=.038,
                      pose=dict(x=808.7, y=185.2, th=59.7, src='interp'), obs_id=1)
        self.m.telemetry('state', moving, 18.)
        self.assertEqual(self.m.phase, 'HOLDING')
        self.assertIsNone(self.m.replan)

    def test_estimated_target_exit_is_not_an_arrival_or_an_off_route_observation(self):
        m = self.m
        x, y, th = m.geom.along('E11', .5)
        moving = dict(self.hold, status='MOVING', error=None, last_node='N02',
                      next_node='N07', dir='fwd', edge=['N02','N07'], progress=.5,
                      pose=dict(x=round(x,1), y=round(y,1), th=round(th,1), src='interp'), obs_id=0)
        m.telemetry('state', moving, 18.)
        self.assertEqual((m.phase, m.route_index), ('TO_N02', 0))
        self.assertIsNone(m.waiting)
        self.assertFalse(m.stops)
        self.assertIsNone(m.replan)

    def test_patch_does_not_reset_heading_or_skip_a_missing_patch(self):
        self.obs(1, 'patch', color='red')
        self.obs(2, 'patch', color='yellow')
        self.assertEqual(self.m.route_check['verdict'], 'unresolved')
        self.assertIsNone(self.m.evidence.location)

    def test_reverse_merge_uses_reverse_branch_labels(self):
        from server.route_evidence import RouteEvidence
        evidence = RouteEvidence(self.m.map, ['N03','J07','J06','N06'])
        evidence.accept(dict(type='split', cmd='right', tracked='right', remaining='right',
                             overlap=False, obs_id=1))
        self.assertEqual(evidence.check['expected'], 'right')
        evidence.accept(dict(type='patch', color='yellow', obs_id=2))
        self.assertEqual(evidence.check['verdict'], 'verified')
        self.assertEqual(evidence.location, ('N06', 'E7~r'))

    def test_junction_hold_keeps_observed_exit_and_requires_patch_check(self):
        self.obs(1, 'split', cmd='right', tracked='left', remaining='left', overlap=False)
        x, y = self.m.geom.nodes['J02']
        self.m.telemetry('state', dict(self.hold, last_node='J02',
            pose=dict(x=x, y=y, src='node', th=None)), 18.)
        self.assertEqual(self.m.phase, 'REPLAN')
        self.assertEqual(self.m.replan['nodes'][:2], ['J02','J03'])
        self.assertEqual(self.m.replan['nodes'][-1], 'N02')
        self.assertTrue(self.m.replan['pending_patch'])
        self.assertFalse(self.m.replan['authorized'])

    def test_late_observation_cannot_make_stale_candidate_current(self):
        self.obs(1, 'patch', color='purple')
        self.m.telemetry('state', dict(self.hold, obs_id=2), 18.)
        self.assertIsNone(self.m.replan)
        self.obs(2, 'turn', kind='uturn', cmd='left')
        self.assertIsNone(self.m.replan)

    def test_server_requests_one_scoped_hold_and_replans_from_observed_edge(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        import json
        from server.charge_trip import ChargeService
        m = self.m
        self.obs(1, 'split', cmd='right', tracked='left', remaining='left', overlap=False)
        x, y, th = m.geom.along('E2', .5)
        moving = dict(self.hold, status='MOVING', error=None, last_node='J02',
                      next_node='J03', dir='fwd', edge=['J02','J03'], progress=.5,
                      pose=dict(x=round(x,1), y=round(y,1), th=round(th,1), src='interp'), obs_id=1)
        with TemporaryDirectory() as folder:
            svc = ChargeService(Path(folder), m.session)
            svc.m, svc.link, svc.client = m, True, Mock()
            svc.client.publish.return_value.rc = 0
            svc.receive('state', moving, 18.)
            self.assertEqual(m.frame(18.)['robots'][0]['status'], 'MOVING')
            svc.receive('state', dict(moving, ts=moving['ts']+.2), 18.2)
            svc.receive('state', dict(moving, ts=moving['ts']+.4, status='ERROR',
                                      error='nav_off_route'), 18.4)
            self.assertTrue(svc.link)
            self.assertEqual(svc.client.publish.call_count, 1)
            args, kwargs = svc.client.publish.call_args
            self.assertEqual((args[0], json.loads(args[1])), (svc.base+'hold', self.scope))
            self.assertEqual(kwargs, dict(qos=1, retain=False))
            self.assertEqual(m.phase, 'REPLAN')
            self.assertEqual(m.replan['nodes'][:2], ['J02','J03'])
            self.assertNotIn('edge_progress', m.replan)
            row = m.frame(18.4)['robots'][0]
            self.assertEqual(row['node'], 'J02')
            self.assertAlmostEqual(row['position']['x'], round(x, 1) / 1000)
            self.assertTrue(m.replan['pending_patch'])
            self.assertFalse(m.replan['authorized'])

    def test_unresolved_or_wrong_order_camera_message_cannot_stop_moving_robot(self):
        self.obs(1, 'split', cmd='right', tracked='left', remaining='left', overlap=True)
        self.m.telemetry('obs', dict(self.scope, type='patch', color='purple',
                                      seq=2, obs_id=2), 2.)
        moving = dict(self.hold, status='MOVING', error=None, last_node='J02', next_node='J07',
                      dir='fwd', edge=['J02','J07'], progress=.038, obs_id=1,
                      pose=dict(x=808.7, y=185.2, th=59.7, src='interp'))
        self.m.telemetry('state', moving, 18.)
        self.assertEqual(self.m.route_check['verdict'], 'unresolved')
        self.assertEqual((self.m.phase, self.m.route_index), ('TO_N02', 0))
        self.assertFalse(self.m.stops)

    def test_outgoing_projection_while_braking_does_not_release_or_disconnect(self):
        self.obs(1, 'patch', color='red')
        self.obs(2, 'patch', color='blue')
        m = self.m
        edge = 'E11'
        node, nxt = m.map.edges[edge]['from'], m.map.edges[edge]['to']
        x, y, th = m.geom.along(edge, .01)
        msg = dict(self.hold, status='MOVING', error=None, last_node=node, next_node=nxt,
                   dir='fwd', edge=[node,nxt], progress=.01, obs_id=2, braking_at=node,
                   pose=dict(x=round(x,1), y=round(y,1), th=round(th,1), src='interp'))
        m.telemetry('state', msg, 18.)
        self.assertEqual(m.phase, 'TO_N02')
        self.assertIsNone(m.waiting)
