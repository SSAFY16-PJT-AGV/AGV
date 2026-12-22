"""Replay the team's serve protocol without a network or motors."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.charge_trip import ChargeService
from server.empty_trip import COMMAND, MAP


class SpurOrderTests(unittest.TestCase):
    def test_each_mapped_spur_order_includes_a_released_mainline_exit(self):
        from server.charge_trip import ChargeMission, plan_trip
        mission = ChargeMission('abcdef1234567890')
        graph = mission.map
        starts = [n for n in graph.nodes if graph.kind(n) == 'spur_end']
        patches = [n for n in graph.nodes if graph.kind(n) == 'patch']
        self.assertTrue(starts and patches)
        for start in starts:
            entry, parent = graph.entry_at(start)['id'], graph.spur_parent(start)
            for target in starts + patches:
                if target == start:
                    continue
                with self.subTest(start=start, target=target):
                    if target == parent:
                        with self.assertRaisesRegex(ValueError, 'exit'):
                            plan_trip(mission.session, start, entry, [parent])
                        with self.assertRaisesRegex(ValueError, 'exit'):
                            plan_trip(mission.session, start, entry, [parent, next(p for p in patches if p != parent)])
                        continue
                    orders = plan_trip(mission.session, start, entry, [target])
                    first = orders[1]
                    self.assertEqual(first['nodes'][:2], [start, parent])
                    self.assertIn(first['released_until'], first['nodes'][2:])
                    self.assertEqual(orders[len(orders)]['released_until'], target)
                    self.assertTrue(all(o['action_at_end'] == {'type': 'none'} for o in orders.values()))


class ChargeTests(unittest.TestCase):
    def setUp(self):
        self.new_session()

    def new_session(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.svc = ChargeService(Path(temp.name), '12345678abcdef01')
        self.m = self.svc.m
        self.sent = []
        self.svc.link = True
        self.svc.client = SimpleNamespace(publish=self.publish)
        self.svc.receive('conn', 'online', 0)
        self.state(0)
        self.svc.watchers['test'] = 0

    def publish(self, topic, payload, qos, retain):
        import json
        self.assertEqual((topic, qos, retain), ('agv/physical-1/order', 1, False))
        self.sent.append(json.loads(payload))
        return SimpleNamespace(rc=0)

    def state(self, now, seq=None, node='D07', status='IDLE', **kw):
        data = dict(robot_session='01ab2345cd6789ef', map_id=MAP, ts=now,
                    last_node=node, status=status, seq=seq, error=None, rejected=None,
                    carrying=None, task=None, edge=None, next_node=None,
                    pose=dict(x=0., y=508., th=0., src='start'),
                    order_id=self.m.order['order_id'] if seq else None,
                    released_until={1:'N01', 2:'N02'}.get(seq))
        self.svc.receive('state', dict(data, **kw), now)
        self.svc.watchers['test'] = now

    def start(self):
        with patch('server.empty_trip.time.monotonic', return_value=.1):
            self.svc.submit(COMMAND)
            with self.assertRaises(ValueError):
                self.svc.submit(COMMAND)
        self.assertEqual([s['released_until'] for s in self.sent], ['N01'])

    def event(self, seq, node, now):
        self.svc.receive('event', dict(type='rear_clear', event_id='evt-'+str(seq),
            map_id=MAP, robot_session='01ab2345cd6789ef',
            order_id=self.m.order['order_id'], seq=seq, stopped_at=node), now)

    def test_two_confirmed_stops_and_one_order(self):
        self.assertEqual(self.m.frame(.05)['robots'][0]['position']['y'], .508)
        self.start()
        self.state(.4, 1, 'N07', 'MOVING')
        self.state(.7, 1, 'N01', 'WAITING')
        self.svc.tick(.8)
        self.assertEqual(len(self.sent), 1)
        self.event(1, 'N01', .9)
        for t in (1., 1.3, 1.6, 1.9, 2.1):
            self.state(t, 1, 'N01', 'WAITING')
            self.svc.tick(t)
        self.assertEqual(self.sent, [self.sent[0], dict(self.sent[0], seq=2, released_until='N02')])
        self.state(2.3, 2, 'N03', 'MOVING')
        self.event(2, 'N02', 2.4)
        self.assertNotEqual(self.m.phase, 'DONE')
        self.state(2.5, 2, 'N02')
        self.svc.tick(2.5)
        self.assertEqual(self.m.phase, 'DONE')

    def test_delay_preserves_mission_and_replaces_stale_twin_pose(self):
        self.start()
        self.state(.3, 1, 'D07', 'MOVING', next_node='N07', edge=['D07','N07'])
        self.svc.watchers['test'] = 1.16
        self.svc.tick(1.16)  # Run 018 first observed the stop at age 0.86.
        self.assertTrue(self.svc.link)
        row = self.m.frame(1.16)['robots'][0]
        self.assertEqual((row['link'], row['node'], row['position'], row['plan']),
                         ('STALE', None, None, []))
        self.assertEqual((self.m.phase, self.m.release, len(self.sent)), ('TO_N01', 1, 1))
        self.state(3., 1, 'N07', 'MOVING', pose=dict(src='node', x=148., y=508., th=None))
        row = self.m.frame(3.1)['robots'][0]
        self.assertEqual((row['link'], row['node'], row['position']['x'], row['plan']),
                         ('ONLINE', 'N07', .148, ['N01']))
        self.assertEqual(len(self.sent), 1)

    def test_delayed_stop_payload_is_not_a_fresh_sample(self):
        self.start()
        self.state(.3, 1, 'N01', 'WAITING')
        self.event(1, 'N01', .35)
        self.state(2., 1, 'N01', 'WAITING', ts=.5)
        self.svc.tick(2.)
        self.assertEqual(self.m.frame(2.)['robots'][0]['link'], 'STALE')
        self.assertEqual(len(self.sent), 1)
        self.state(2.1, 1, 'N01', 'WAITING')
        self.svc.tick(2.1)
        self.assertEqual(len(self.sent), 2)
        self.state(2.4, 2, 'N02')
        self.event(2, 'N02', 3.6)
        self.svc.watchers['test'] = 3.6
        self.svc.tick(3.6)
        self.assertEqual(self.m.phase, 'TO_N02')
        self.state(3.7, 2, 'N02')
        self.svc.tick(3.7)
        self.assertEqual(self.m.phase, 'DONE')

    def test_older_packet_cannot_replace_newer_position_or_stop_service(self):
        self.start()
        self.state(.4, 1, 'N07', 'MOVING')
        self.state(.6, 1, 'D07', 'MOVING', ts=.25)
        self.assertEqual((self.m.last['last_node'], self.m.received), ('N07', .4))
        self.assertTrue(self.svc.link)

    def test_real_disconnect_restores_telemetry_only(self):
        self.start()
        self.state(.3, 1, 'N07', 'MOVING')
        self.svc.receive('conn', 'offline', .31)
        self.assertTrue(self.svc.link)
        self.assertEqual(self.m.frame(.32)['robots'][0]['link'], 'OFFLINE')
        self.svc.receive('conn', 'online', .4)
        self.assertIsNone(self.m.frame(.41)['robots'][0]['position'])
        self.assertEqual(self.m.phase, 'RECOVERY')
        self.state(.5, 1, 'N07', 'ERROR', error='link_lost',
                   pose=dict(src='node', x=148., y=508., th=None))
        row = self.m.frame(.52)['robots'][0]
        self.assertEqual((row['link'], row['position']['x'], row['reason'], row['plan']),
                         ('ONLINE', .148, 'link_lost', []))
        self.event(1, 'N01', .55)
        self.state(2., 1, 'N01', 'WAITING', pose=dict(src='node', x=466., y=148., th=.6))
        self.svc.tick(2.)
        self.assertEqual((self.m.phase, self.m.release, len(self.sent)), ('RECOVERY', 1, 1))
        self.assertFalse(self.m.stops)
        self.assertIsNone(self.m.waiting)
        self.assertEqual(self.m.frame(2.)['robots'][0]['node'], 'N01')

    def test_recovery_rejects_unverified_positions_and_pending_release(self):
        self.start()
        self.state(.3, 1, 'N01', 'WAITING')
        self.event(1, 'N01', .32)
        self.svc.receive('conn', 'offline', .4)
        self.svc.receive('conn', 'online', .45)
        good = dict(self.m.last, ts=.5, status='ERROR', error='link_lost',
                    pose=dict(src='node', x=466., y=148., th=.6))
        for change in (dict(robot_session='new'), dict(map_id='other'), dict(seq=2),
                       dict(order_id='other'), dict(released_until='N02'), dict(last_node='N02'),
                       dict(pose=None), dict(pose=dict(src='node', x=0., y=0., th=0.))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.m.telemetry('state', dict(good, **change), .5)
        self.assertIsNone(self.m.frame(.51)['robots'][0]['position'])
        self.svc.receive('state', dict(good, ts=2.), 2.)
        self.svc.watchers['test'] = 2.
        self.svc.tick(2.)
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.m.stops)
        self.assertIsNone(self.m.waiting)

    def test_explicit_stop_and_total_deadline_still_apply_during_silence(self):
        for age in (1., 91.):
            with self.subTest(age=age):
                self.new_session()
                self.start()
                self.svc.watchers['test'] = age
                if age == 1.:
                    (self.svc.folder/'STOP').touch()
                self.svc.tick(age)
                self.assertFalse(self.svc.link)
                self.assertEqual(self.m.phase, 'STOP')

    def test_reconnect_waits_through_early_or_unverified_packets(self):
        self.start()
        self.state(.3, 1, 'N07', 'MOVING')
        self.svc.receive('conn', 'offline', .4)
        self.state(.41, 1, 'N01', 'ERROR', error='event_unconfirmed')
        self.svc.receive('conn', 'online', .5)
        self.state(.55, 1, 'N01', 'ERROR', error='event_unconfirmed',
                   next_node='J02', edge=['N01','J02'])
        self.assertIsNone(self.m.frame(.56)['robots'][0]['position'])
        self.state(.6, 1, 'N01', 'ERROR', error='event_unconfirmed',
                   pose=dict(src='node', x=466., y=148., th=.6))
        row = self.m.frame(.65)['robots'][0]
        self.assertEqual((row['position']['x'], row['reason']), (.466, 'event_unconfirmed'))
        self.assertTrue(self.svc.link)
        self.assertEqual(self.m.phase, 'RECOVERY')
        self.assertIsNone(self.m.waiting)
        self.assertEqual(len(self.sent), 1)

    def test_link_loss_report_without_offline_only_recovers_verified_edge(self):
        self.start()
        self.state(.3, 1, 'D07', 'MOVING')
        edge = dict(error='link_lost', edge=['D07','N07'], next_node='N07',
                    progress=.5, pose=dict(src='spur', x=74., y=508., th=0.))
        self.state(.4, 1, 'D07', 'ERROR', **edge)
        self.assertEqual(self.m.phase, 'RECOVERY')
        self.assertEqual(self.m.frame(.5)['robots'][0]['position']['x'], .074)
        self.state(.6, 1, 'D07', 'ERROR', **dict(edge, progress=.8))
        self.assertIsNone(self.m.frame(.6)['robots'][0]['position'])
        self.assertEqual(self.m.last['ts'], .4)
        self.assertTrue(self.svc.link)

    def test_in_flight_position_from_before_disconnect_is_not_redisplayed(self):
        self.start()
        self.state(.2, 1, 'N07', 'MOVING')
        self.svc.receive('conn', 'offline', .45)
        self.svc.receive('conn', 'online', .55)
        self.state(.6, 1, 'N07', 'MOVING', ts=.32,
                   pose=dict(src='node', x=148., y=508., th=None))
        self.assertIsNone(self.m.frame(.61)['robots'][0]['position'])
        self.assertEqual(self.m.last['ts'], .2)

    def test_wrong_stop_blocks_next_release(self):
        self.start()
        self.state(.3, 1, 'N01', 'WAITING')
        with self.assertRaises(ValueError):
            self.event(1, 'N02', .5)
        self.assertEqual(len(self.sent), 1)

    def test_unrelated_edge_cannot_refresh_telemetry_or_allow_another_release(self):
        self.start()
        self.state(.4, 1, 'N07', 'MOVING', next_node='N01')
        with self.assertRaises(ValueError):
            self.state(.55, 1, 'N05', 'MOVING', edge=['N05', 'N08'], next_node='N08')
        self.assertEqual(self.m.received, .4)
        self.assertEqual(self.m.last['last_node'], 'N07')
        self.assertEqual(self.m.phase, 'FAILED')
        self.event(1, 'N01', .9)
        for t in (1., 1.5, 2.1):
            self.state(t, 1, 'N01', 'WAITING')
            self.svc.tick(t)
        self.assertEqual(len(self.sent), 1)

    def test_backward_unknown_and_unreleased_motion_are_rejected(self):
        for last, nxt, edge in (
                ('D07', 'N07', ['D07', 'N07']),
                (None, None, None),
                ('N07', 'N02', None),
                ('N07', 'N01', ['N07', 'N02']),
                ('N07', None, ['N07', 'N01']),
                ('N01', 'J02', ['N01', 'J02']),
                ('J02', None, None)):
            with self.subTest(last=last, nxt=nxt, edge=edge):
                self.new_session()
                self.start()
                self.state(.2, 1, 'N07', 'MOVING')
                with self.assertRaises(ValueError):
                    self.state(.3, 1, last, 'MOVING', next_node=nxt, edge=edge)
                self.assertEqual(self.m.phase, 'FAILED')
                self.assertEqual(self.m.route_index, 1)

    def test_hold_cannot_claim_a_next_node(self):
        self.start()
        with self.assertRaises(ValueError):
            self.state(.3, 1, 'N01', 'WAITING', next_node='J02')
        self.assertIsNone(self.m.waiting)

    def test_turn_and_final_approach_are_not_stop_proof(self):
        self.start()
        self.state(.2, 1, 'D07', 'MOVING', next_node='N07', edge=['D07', 'N07'])
        self.state(.3, 1, 'N07', 'MOVING', next_node='N01')
        self.state(.4, 1, 'N01', 'MOVING')
        self.event(1, 'N01', .5)
        self.state(1.6, 1, 'N01', 'MOVING')
        self.svc.tick(1.6)
        self.assertEqual(self.m.route_index, 2)
        self.assertEqual(self.m.phase, 'TO_N01')
        self.assertEqual(len(self.sent), 1)

    def test_off_route_without_camera_evidence_waits_for_location(self):
        self.start()
        self.state(.3, 1, 'N07', 'ERROR', error='nav_off_route')
        self.assertEqual(self.m.phase, 'LOCATING')
        self.assertTrue(self.svc.link)
        self.assertIsNone(self.m.replan)
        self.assertEqual(self.m.reason, 'nav_off_route')
        self.assertEqual(len(self.sent), 1)

    def test_editor_lost_at_stop(self):
        self.start()
        self.event(1, 'N01', .3)
        self.state(.4, 1, 'N01', 'WAITING')
        self.svc.watchers.clear()
        self.svc.tick(.5)
        self.assertEqual(self.m.phase, 'STOP')
        self.assertEqual(len(self.sent), 1)

    def test_offline_blocks_submit(self):
        self.svc.receive('conn', 'offline', .1)
        with patch('server.empty_trip.time.monotonic', return_value=.2):
            with self.assertRaises(ValueError):
                self.svc.submit(COMMAND)
        self.assertFalse(self.sent)

    def test_new_receiver_requires_hold_subscription_before_first_release(self):
        self.state(.05, obs_id=0, hold_ready=False)
        with self.assertRaises(ValueError):
            self.m.start(COMMAND, .1)
        self.assertFalse(self.m.sent)

    def test_deferred_observation_blocks_extension_until_checked(self):
        self.start()
        self.state(.2, 1, 'N01', 'WAITING', obs_id=1)
        self.event(1, 'N01', .3)
        self.state(1.4, 1, 'N01', 'WAITING', obs_id=1)
        self.svc.tick(1.4)
        self.assertEqual(self.m.release, 1)
        self.svc.receive('obs', dict(type='patch', color='orange', obs_id=1,
            robot_session=self.m.device, order_id=self.m.order['order_id'], seq=1, map_id=MAP), 1.41)
        self.svc.tick(1.42)
        self.assertEqual(self.m.release, 2)
        self.assertEqual(self.m.remaining, ['N02'])

    def test_bad_display_sample_does_not_stop_service_or_change_camera_counter(self):
        self.state(.05, obs_id=0, hold_ready=True)
        self.start()
        self.state(.2, 1, 'N07', 'MOVING', obs_id=1,
                   pose=dict(src='node', x=148., y=508., th=None))
        for n, x in enumerate((10000., float('nan'))):
            self.state(.3 + n*.1, 1, 'N01', 'MOVING', obs_id=99, dir='fwd',
                       next_node='J02', edge=['N01', 'J02'], progress=.243,
                       pose=dict(x=x, y=148.1, th=.1, src='interp'))
            self.assertEqual((self.m.received, self.m.obs_id, self.m.phase), (.2, 1, 'TO_N01'))
        self.state(.5, 1, 'N07', 'MOVING', obs_id=1, dir='fwd',
                   next_node='N01', edge=['N07', 'N01'], progress=0.,
                   pose=dict(x=148.3, y=612.5, th=-90.2, src='interp'))
        self.assertEqual(self.m.received, .5)
        self.assertTrue(self.svc.link)
        self.assertEqual(len(self.sent), 1)
        with self.assertRaisesRegex(ValueError, 'order mismatch'):
            self.state(.6, 1, 'N07', 'MOVING', order_id='other', obs_id=2, dir='fwd',
                       next_node='N01', edge=['N07', 'N01'], progress=0.,
                       pose=dict(x=0., y=0., th=0., src='interp'))


class PlacedOrderTests(unittest.TestCase):
    def test_every_map_entry_roundtrips_through_robot_pose_and_server_planner(self):
        from agv.link import FakeLink, LinkController
        from agv.nav import NavMap, Navigator
        from agv.spur_start import SpurNavigator
        from server.charge_trip import ChargeMission, RAW
        graph = NavMap(RAW)
        visited = set()
        for incoming, edge in graph.edges.items():
            node = edge['to']
            with self.subTest(node=node, incoming=incoming):
                spur = graph.spur_parent(node) is not None
                nav = (SpurNavigator(graph, node) if spur else
                       Navigator(graph, start=node, start_dir=edge['dir']))
                link = FakeLink('physical-1')
                ctl = LinkController(link, nav, RAW, start_node=node)
                ctl.runner = SimpleNamespace(state='hold', hold_reason='wait_order',
                                             finished=False, odo=0, resume=nav.resumed)
                mission = ChargeMission('12345678abcdef01')
                mission.online = True
                report = ctl.state(now=1.)
                if not spur:
                    # Stock --start is an approach, not proof of arrival. Keep
                    # testing the planner's confirmed-node wire contract separately.
                    with self.assertRaises(ValueError):
                        mission.telemetry('state', report, 1.)
                    x, y = mission.geom.nodes[node]
                    th = mission.geom.heading_at_end(incoming)
                    report = dict(report, pose=dict(x=round(x, 1), y=round(y, 1),
                                                    th=round(th, 1), src='node'))
                command = COMMAND
                if spur and mission.targets[0] == graph.spur_parent(node):
                    # Reject this release at both ends, even for a legacy publisher.
                    with self.assertRaisesRegex(ValueError, 'exit from the spur'):
                        mission.telemetry('state', report, 1.)
                    self.assertFalse(mission.sent)
                    ctl._handle(dict(order_id='legacy', seq=1, map_id=MAP,
                                     nodes=[node, graph.spur_parent(node)],
                                     released_until=graph.spur_parent(node), action_at_end={'type': 'none'}))
                    self.assertEqual(ctl.n_orders, 0)
                    self.assertIn('exit from the spur', ctl.rejected['reason'])
                    mission = ChargeMission('12345678abcdef01', ['N02'])
                    mission.online = True
                    command = '이동'
                mission.telemetry('state', report, 1.)
                self.assertEqual(mission.origin, (node, incoming))
                order = mission.start(command, 1.1)
                self.assertEqual(order['nodes'][0], node)
                self.assertEqual(mission.releases[len(mission.orders)], 'N02')
                ctl._handle(order)
                self.assertEqual(ctl.n_orders, 1, ctl.rejected)
                self.assertFalse(link.events)
                visited.add(node)
        self.assertEqual(visited, set(graph.nodes))

    def ready(self, node, x, y, th, stops=None):
        from server.charge_trip import ChargeMission
        mission = ChargeMission('12345678abcdef01', **({} if stops is None else {'stops': stops}))
        mission.online = True
        msg = dict(robot_session='agv1', map_id=MAP, ts=1., last_node=node, status='IDLE',
                   seq=None, error=None, rejected=None, carrying=None, task=None, edge=None,
                   next_node=None, pose=dict(x=x, y=y, th=th, src='node'),
                   order_id=None, released_until=None)
        mission.telemetry('state', msg, 1.)
        return mission

    def projected_trip(self):
        """Selected field 19 estimates, with a local session and compressed times."""
        m = self.ready('N01', 466., 148., .6, ['N02'])
        order = m.start('이동', 1.1)
        samples = [
            ('J02', 'J07', .038, 808.7, 185.2, 59.7),
            ('J07', 'N03', .018, 781.6, 866.5, 179.0),
            ('N03', 'N02', .571, 495.3, 869.3, -179.5),
            # Reconstructed from the recorded right split and final odometry.
            ('J02', 'J07', .276, 852.1, 352.5, 83.9),
        ]
        reports = [dict(m.last, ts=t, seq=1, order_id=order['order_id'], status='MOVING',
                        released_until='N02', last_node=a, next_node=b, edge=[a, b],
                        progress=p, dir='fwd', pose=dict(src='interp', x=x, y=y, th=th))
                   for t, (a, b, p, x, y, th) in zip((1.2, 1.4, 1.6, 1.8), samples)]
        return m, reports

    def test_field030_patch_corrects_distance_even_after_passing_another_node(self):
        # Received states from the blue-to-green run. The second coordinate
        # is behind the start of E12 because the camera leads the axle.
        m = self.ready('N02', 343., 868., -179.5, ['N05'])
        order = m.start('이동', 1.1)
        scope = dict(robot_session='agv1', map_id=MAP, order_id=order['order_id'], seq=1)
        m.telemetry('obs', dict(scope, type='patch', color='blue', obs_id=1), 1.2)
        ahead = dict(m.last, **scope)
        ahead.update(ts=11., status='MOVING', released_until='N05', obs_id=1,
                     last_node='N01', next_node='J02', edge=['N01', 'J02'], dir='fwd',
                     progress=.243, pose=dict(src='interp', x=545.9, y=148.1, th=.1))
        m.telemetry('state', ahead, 11.)
        before = m.frame(11.)['robots'][0]
        m.telemetry('obs', dict(scope, type='patch', color='pink', obs_id=2), 11.266)
        pending = m.frame(11.266)['robots'][0]
        self.assertEqual((pending['node'], pending['position']['y']), ('N07', .508))
        self.assertEqual(m.received, 11.)
        corrected = dict(ahead, ts=11.252, obs_id=2, last_node='N07', next_node='N01',
                         edge=['N07', 'N01'], progress=0.,
                         pose=dict(src='interp', x=148.3, y=612.5, th=-90.2))
        m.telemetry('state', corrected, 11.266)
        self.assertEqual((before['node'], before['plan'][0]), ('N02', 'N07'))
        self.assertEqual((m.phase, m.route_index, m.route_check['verdict']), ('TO_N05', 1, 'verified'))
        row = m.frame(11.27)['robots'][0]
        self.assertEqual((row['node'], row['plan'][0]), ('N07', 'N01'))
        self.assertAlmostEqual(row['position']['y'], .6125)
        self.assertIsNone(m.waiting)
        self.assertFalse(m.stops)

    def test_reverse_projection_on_a_different_road_does_not_confirm_direction(self):
        m = self.ready('N01', 466., 148., .6, ['N02'])
        order = m.start('이동', 1.1)
        x, y, th = m.geom.along('E10~r', .5)
        sample = dict(m.last, ts=1.3, seq=1, order_id=order['order_id'], status='MOVING',
                      released_until='N02', last_node='N02', next_node='N03', edge=['N02','N03'],
                      obs_id=0, dir='rev', progress=.5,
                      pose=dict(src='interp', x=round(x, 1), y=round(y, 1), th=round(th, 1)))
        m.telemetry('state', sample, 1.3)
        self.assertEqual((m.phase, m.route_index), ('TO_N02', 0))
        self.assertIsNone(m.waiting)
        self.assertIsNone(m.replan)

    def test_field19_corrects_projection_without_confirming_a_stop(self):
        m, reports = self.projected_trip()
        for report in reports[:-1]:
            m.telemetry('state', report, report['ts'])
        self.assertEqual(m.route_index, 0)
        self.assertEqual(m.frame(1.6)['robots'][0]['plan'][0], 'J02')
        m.telemetry('obs', dict(m.last, type='split', obs_id=1, tracked='right',
                                 remaining='right', cmd='right', overlap=False), 1.7)
        m.telemetry('state', dict(reports[-1], obs_id=1), 1.8)
        self.assertEqual((m.phase, m.route_index, m.received), ('TO_N02', 1, 1.8))
        row = m.frame(1.8)['robots'][0]
        self.assertEqual((row['node'], row['plan']), ('J02', ['J07', 'N03', 'N02']))
        self.assertAlmostEqual(row['position']['y'], .3525)
        self.assertEqual(m.stops, {})
        self.assertIsNone(m.waiting)
        self.assertEqual(m.release, 1)
        for t, report in zip((2., 2.2, 2.4), reports[1:]):
            m.telemetry('state', dict(report, ts=t, obs_id=1), t)
            self.assertEqual((m.phase, m.route_index), ('TO_N02', 1))
        self.assertEqual(m.frame(2.4)['robots'][0]['plan'][0], 'J07')

    def test_malformed_or_unscoped_estimates_cannot_replace_the_last_valid_sample(self):
        for change in (
                dict(dir='rev'), dict(edge=None), dict(progress=None), dict(progress=1.2),
                dict(progress=float('nan')), dict(progress=.75), dict(pose=None),
                dict(pose=dict(src='node', x=852.1, y=352.5, th=83.9)),
                dict(pose=dict(src='interp', x=852.1, y=352.5, th=-96.1)),
                dict(edge=['J07', 'J02']), dict(edge=['J02', 'J03'], next_node='J03'),
                dict(last_node='N04', next_node='J03', edge=['N04', 'J03']),
                dict(seq=2), dict(order_id='other'), dict(released_until='N03'),
                dict(robot_session='other'), dict(ts=1.6), dict(ts=float('nan'))):
            with self.subTest(change=change):
                m, reports = self.projected_trip()
                for report in reports[:-1]:
                    m.telemetry('state', report, report['ts'])
                with self.assertRaises(ValueError):
                    m.telemetry('state', dict(reports[-1], **change), 1.8)
                self.assertEqual((m.route_index, m.last, m.received), (0, reports[2], 1.6))

    def test_distance_corrections_survive_skipped_frames_and_reporting_gaps(self):
        for case in ('unseen', 'late', 'interrupted'):
            with self.subTest(case=case):
                m, reports = self.projected_trip()
                if case == 'interrupted':
                    for report in reports[1:]:
                        report['ts'] += 1
                start = 1 if case == 'unseen' else 0
                for report in reports[start:-1]:
                    m.telemetry('state', report, report['ts'])
                now = 3. if case == 'late' else reports[-1]['ts']
                m.telemetry('state', reports[-1], now)
                self.assertEqual((m.phase, m.route_index), ('TO_N02', 0))
                if case == 'late':
                    self.assertEqual(m.frame(now)['robots'][0]['link'], 'STALE')
                self.assertIsNone(m.waiting)

    def test_movement_after_either_stop_receipt_is_rejected(self):
        for case in ('rear_clear', 'idle'):
            with self.subTest(case=case):
                m, reports = self.projected_trip()
                for report in reports[:-1]:
                    m.telemetry('state', report, report['ts'])
                if case == 'rear_clear':
                    m.telemetry('event', dict(m.last, type='rear_clear', event_id='e',
                                              stopped_at='N02'), 1.7)
                if case == 'idle':
                    m.telemetry('state', dict(m.last, status='IDLE', ts=1.7, last_node='N02',
                                             edge=None, next_node=None, pose=None), 1.7)
                last, received = m.last, m.received
                with self.assertRaisesRegex(ValueError, 'motion after stop'):
                    m.telemetry('state', reports[-1], 1.8)
                self.assertEqual((m.last, m.received), (last, received))

    def test_old_projection_cannot_rewind_an_observed_patch(self):
        m, reports = self.projected_trip()
        for report in reports[:3]:
            m.telemetry('state', report, report['ts'])
        m.telemetry('obs', dict(m.last, type='patch', color='red', obs_id=1), 1.7)
        for t, sample in ((1.8, reports[1]), (2., reports[-1])):
            m.telemetry('state', dict(sample, ts=t, obs_id=1), t)
            row = m.frame(t)['robots'][0]
            self.assertEqual((m.route_index, row['node'], row['plan']), (3, 'N03', ['N02']))
            self.assertEqual(m.phase, 'TO_N02')

    def test_milk_from_supply_uses_one_release_and_known_heading(self):
        for heading, route in [(0.6, ['N01', 'J02', 'J07', 'N03', 'N02']),
                               (-179.9, ['N01', 'N07', 'N02'])]:
            with self.subTest(heading=heading):
                m = self.ready('N01', 466, 148, heading)
                order = m.start(COMMAND, 1.1)
                self.assertEqual(order['nodes'], route)
                self.assertEqual(order['released_until'], 'N02')
                self.assertEqual(order['action_at_end'], {'type': 'none'})
                self.assertEqual(m.frame(1.1)['robots'][0]['plan'], route[1:])
                end = dict(m.last, ts=2., seq=1, order_id=order['order_id'],
                           released_until='N02', last_node='N02')
                m.telemetry('state', end, 2.)
                self.assertEqual(m.waiting, 2.)

    def test_second_charger_takes_the_other_mainline_direction(self):
        m = self.ready('D08', 1982, 508, -180)
        order = m.start(COMMAND, 1.1)
        self.assertEqual(order['nodes'], ['D08','N08','N05','N04','J03','J02','N01','N07','N02'])
        self.assertEqual(order['released_until'], 'N01')

    def test_wrong_or_moving_start_cannot_change_the_route(self):
        for pose in [(0, 508, 180), (0, 868, 0), (0, 508, None)]:
            with self.assertRaises(ValueError):
                self.ready('D07', *pose)
        m = self.ready('D07', 0, 508, 0)
        with self.assertRaises(ValueError):
            m.telemetry('state', dict(m.last, ts=2., last_node='D08',
                        pose=dict(x=1982, y=508, th=180, src='node')), 2.)

    def test_single_destination_can_be_a_charger(self):
        m = self.ready('N03', 693, 868, 179, ['D07'])
        with self.assertRaises(ValueError):
            m.start(COMMAND, 1.1)
        order = m.start('이동', 1.2)
        self.assertEqual(order['nodes'], ['N03','N02','N07','D07'])
        self.assertEqual(order['released_until'], 'D07')

    def test_editor_displays_an_arbitrary_final_node_without_the_milk_route(self):
        m = self.ready('N01', 466., 148., .6, ['N03'])
        order = m.start('이동', 1.1)
        m.telemetry('state', dict(m.last, ts=2., seq=1, order_id=order['order_id'],
                    released_until='N03', last_node='N03',
                    pose=dict(x=693., y=868., th=179., src='node')), 2.)
        m.phase = 'DONE'
        row = m.frame(2.1)['robots'][0]
        self.assertEqual((row['node'], row['position']['x'], row['plan']), ('N03', .693, []))

    def test_return_to_start_needs_completed_first_leg_and_distinct_receipts(self):
        m = self.ready('N02', 343, 868, 9.8)
        first = m.start(COMMAND, 1.1)
        self.assertEqual(first['nodes'], ['N02', 'N03', 'J07', 'J02', 'N01'])
        second = m.orders[2]
        self.assertEqual(second['nodes'], ['N01', 'N07', 'N02'])
        self.assertNotEqual(second['order_id'], first['order_id'])
        self.assertEqual(second['seq'], 1)
        e = dict(robot_session='agv1', map_id=MAP, order_id=first['order_id'],
                 type='rear_clear', event_id='one', seq=1, stopped_at='N01')
        m.telemetry('event', e, 2.)
        with self.assertRaises(ValueError):
            m.telemetry('event', dict(e, order_id=second['order_id'], stopped_at='N02'), 2.1)
        self.assertEqual(list(m.stops), [1])

    def test_turnbacks_are_split_at_the_turn_not_the_repeated_junction(self):
        m = self.ready('J02', 794.6, 161.1, 7.4)
        self.assertEqual(m.start(COMMAND, 1.1)['nodes'], ['J02','J03','N04'])
        self.assertEqual(m.orders[2]['nodes'], ['N04','J03','J02','N01'])
        self.assertEqual(m.orders[3]['nodes'], ['N01','N07','N02'])
