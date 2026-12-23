"""In-memory stop evidence and first order. No camera, broker, or hardware."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from agv import robotcfg
from agv.link import FakeLink, LinkController
from agv.nav import NavMap, Navigator
from agv.nav.navigator import ConfirmedStart, ConfirmedWestStart
from agv.runner import ExploreRunner
from server.charge_trip import ChargeMission, RAW, start_edge


class ConfirmedStartTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        clock = patch('agv.nav.navigator.time', SimpleNamespace(monotonic=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        self.map = NavMap(RAW)

    def proof(self):
        return ConfirmedStart('physical-2', 'N06', 'E7~r', uuid.uuid4().hex,
                              'a' * 64, True, True, True, self.now)

    def prepare(self, ordinary=False):
        self.original = self.proof()
        self.nav = (Navigator(self.map, start='N06', start_dir='r') if ordinary
                    else Navigator.from_confirmed_start(self.map, self.original))
        self.link = FakeLink('physical-2')
        self.link.hold_ready = True
        self.link.publish_observation = Mock(return_value=True)
        self.runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                                    explorer=self.nav, robot_id='physical-2')
        self.ctl = LinkController(self.link, self.nav, RAW, start_node='N06')
        self.ctl.attach(self.runner)

    def order(self):
        self.mission = ChargeMission('0123456789abcdef', ['N03'], slot='02')
        self.mission.receiver_connection(True, 1.)
        self.mission.telemetry('state', self.ctl.state(1.), 1.)
        self.assertEqual((self.mission.phase, self.mission.origin), ('READY', ('N06', 'E7~r')))
        return self.mission.start('이동', 1.1)

    def assert_blocked(self, order):
        self.link.send(order)
        report = self.ctl.step(1.2)
        self.assertEqual((report['status'], report['last_node'], report['pose']), ('ERROR', None, None))
        self.assertEqual((self.runner.state, self.ctl.n_orders), ('hold', 0))
        self.assertIsNone(self.ctl.book.current)
        self.assertFalse(self.nav.confirmed_start_pending)
        self.assertFalse(self.link.events)
        with self.assertRaises(ValueError):
            self.nav.refresh_confirmed_start(self.original._replace(observed_at=self.now))

    def test_real_planner_accepts_pose_and_consumes_it_once(self):
        self.prepare()
        for _ in range(4):
            self.now += .25
            self.nav.refresh_confirmed_start(self.original._replace(observed_at=self.now))
            state = self.ctl.state(1.)
            self.assertEqual(state['pose'], dict(x=1493., y=868., th=-.6, src='node'))
            self.assertEqual((state['status'], state['last_node'], state['dir']), ('IDLE', 'N06', 'rev'))
            self.assertEqual((state['edge'], state['next_node'], state['progress']), (None, None, None))
            self.assertEqual((state['obs_id'], state['hold_ready']), (0, True))
            self.assertTrue(self.nav.confirmed_start_pending)
        order = self.order()
        self.assertEqual(order['nodes'], ['N06', 'J06', 'J07', 'N03'])
        self.assertEqual(order['action_at_end'], {'type': 'none'})
        self.link.send(order)
        moving = self.ctl.step(1.2)
        self.assertEqual((self.ctl.n_orders, self.nav.n_obs), (1, 0))
        self.assertEqual((self.runner.state, self.runner._piv['kind'], self.runner._piv['side']),
                         ('pivot', 'uturn', 'left'))
        self.assertEqual(moving['status'], 'MOVING')
        self.assertNotEqual((moving['pose'] or {}).get('src'), 'node')
        self.mission.telemetry('state', moving, 1.2)
        self.assertEqual(self.mission.frame(1.2)['robots'][1]['node'], 'N06')
        self.assertFalse(self.nav.confirmed_start_pending)
        self.assertFalse(self.link.events)
        self.link.publish_observation.assert_not_called()
        self.now += 1.
        with self.assertRaises(ValueError):
            self.nav.refresh_confirmed_start(self.original._replace(observed_at=self.now))
        self.assertIsNone(self.ctl.state(2.)['error'])

    def test_ordinary_start_is_still_pre_patch(self):
        self.prepare(ordinary=True)
        state = self.ctl.state(1.)
        self.assertEqual(state['pose']['src'], 'start')
        with self.assertRaises(ValueError):
            start_edge(self.map, self.ctl.geom, 'N06', state['pose'])

    def test_strict_evidence(self):
        proof = self.proof()
        for invalid in (None, tuple(proof), proof._asdict()):
            with self.assertRaises(ValueError):
                Navigator.from_confirmed_start(self.map, invalid)
        for field, wrong in (
                ('robot_id', 'physical-1'), ('node', 'N03'), ('incoming_edge', 'E6'),
                ('trial_id', 'unknown'), ('reference_sha256', 'z' * 64),
                ('operator_confirmed', 1), ('operator_confirmed', False),
                ('image_verified', False), ('stationary', False), ('stationary', 'yes'),
                ('observed_at', 10), ('observed_at', 10.001), ('observed_at', 9.5),
                ('observed_at', float('nan')), ('observed_at', float('inf'))):
            with self.subTest(field=field, value=wrong), self.assertRaises(ValueError):
                Navigator.from_confirmed_start(self.map, self.proof()._replace(**{field: wrong}))
        self.map.edges['E7~r']['from'] = 'N03'
        with self.assertRaises(ValueError):
            Navigator.from_confirmed_start(self.map, proof)

    def test_west_needs_its_own_live_evidence_and_distinct_trial(self):
        east = self.proof()
        west = ConfirmedWestStart('physical-2', 'N06', 'E6', uuid.uuid4().hex,
                                  'b' * 64, True, True, True, self.now)
        east_image = 'd96662f3838e0eba670d343e72beaa17ecf37455ba596385cddb26874ffc334b'
        for invalid in (east._replace(incoming_edge='E6'), west._replace(incoming_edge='E7~r'),
                        west._replace(reference_sha256=east_image), west._replace(image_verified=False),
                        west._replace(operator_confirmed=False), west._replace(stationary=False),
                        west._replace(observed_at=self.now-.5), west._replace(robot_id='physical-1')):
            with self.assertRaises(ValueError):
                Navigator.from_confirmed_start(self.map, invalid)
        previous = Navigator.from_confirmed_start(self.map, east)
        with self.assertRaises(ValueError):
            Navigator.from_confirmed_start(self.map, west._replace(trial_id=east.trial_id))
        nav = Navigator.from_confirmed_start(self.map, west)
        self.assertEqual(nav.confirmed_start_edge, 'E6')
        self.now += .1
        nav.refresh_confirmed_start(west._replace(observed_at=self.now))
        self.now += .1
        for instance, switched in ((nav, east), (previous, west)):
            with self.assertRaises(ValueError):
                instance.refresh_confirmed_start(switched._replace(observed_at=self.now))
            self.assertFalse(instance.confirmed_start_pending)

    def test_west_refuses_wrong_mainline(self):
        self.map.edges['E6']['from'] = 'J06'
        west = ConfirmedWestStart('physical-2', 'N06', 'E6', uuid.uuid4().hex,
                                  'b' * 64, True, True, True, self.now)
        with self.assertRaises(ValueError):
            Navigator.from_confirmed_start(self.map, west)

    def test_expiry_cannot_be_renewed_or_masked_by_telemetry_clock(self):
        self.prepare()
        order = self.order()
        self.now += .5
        with self.assertRaises(ValueError):
            self.nav.refresh_confirmed_start(self.original._replace(observed_at=self.now))
        self.assert_blocked(order)
        self.prepare()
        order = self.order()
        self.now += .51
        self.assertIsNone(self.ctl.state(0.)['pose'])
        self.assert_blocked(order)
        self.prepare()
        order = self.order()
        self.now += .51
        self.assert_blocked(order)

    def test_invalid_refresh_permanently_revokes_the_proof(self):
        for changes in ({'trial_id': uuid.uuid4().hex}, {'reference_sha256': 'b' * 64},
                        {'stationary': False}, {'image_verified': False}, {'operator_confirmed': False},
                        {'observed_at': self.now}):
            with self.subTest(changes=changes):
                self.prepare()
                order = self.order()
                self.now += .1
                proof = self.original._replace(observed_at=self.now)._replace(**changes)
                with self.assertRaises(ValueError):
                    self.nav.refresh_confirmed_start(proof)
                self.assert_blocked(order)

    def test_no_replay_or_alternate_start(self):
        self.prepare()
        with self.assertRaises(ValueError):
            Navigator.from_confirmed_start(self.map, self.original)
        with self.assertRaises(ValueError):
            LinkController(self.link, self.nav, RAW, start_node='N06')
        with self.assertRaises(ValueError):
            self.ctl.attach(self.runner)
        nav = Navigator.from_confirmed_start(self.map, self.proof())
        with self.assertRaises(ValueError):
            nav.set_goal('N03')
        with self.assertRaises(ValueError):
            nav.set_route(['N06', 'J06', 'J07', 'N03'])
        with self.assertRaises(ValueError):
            LinkController(self.link, nav, RAW, start_node='N03')
        self.link.robot_id = 'physical-1'
        with self.assertRaises(ValueError):
            LinkController(self.link, nav, RAW, start_node='N06')

    def test_motion_or_disconnect_invalidates_the_stop(self):
        for attr, value in (('odo', .1), ('u', .01), ('yaw_mm', 1.), ('_sent', (.01, -.01)),
                            ('last_cmd', (.1, .1)), ('hold_reason', 'line_lost')):
            with self.subTest(attr=attr):
                self.prepare()
                order = self.order()
                setattr(self.runner, attr, value)
                self.assert_blocked(order)
        self.prepare()
        order = self.order()
        self.link.connected = False
        self.assertIsNone(self.ctl.state(1.15)['pose'])
        self.link.connected = True
        self.assert_blocked(order)
        self.prepare()
        order = self.order()
        self.link.disconnect_pending = lambda: True
        self.assert_blocked(order)

    def test_no_ready_before_hold_subscription(self):
        self.prepare()
        self.link.hold_ready = False
        self.assertIsNone(self.ctl.here())
        self.assertIsNone(self.ctl.state(1.)['pose'])
        self.link.hold_ready = True
        self.assertEqual(self.ctl.here(), 'N06')

    def test_invalid_orders_are_still_rejected(self):
        for change in (dict(map_id='wrong'), dict(action_at_end={'type': 'pick'}),
                       dict(nodes=['N02', 'N03'])):
            with self.subTest(change=change):
                self.prepare()
                self.link.send(dict(self.order(), **change))
                self.ctl.step(1.2)
                self.assertIsNotNone(self.ctl.rejected)
                self.assertIsNone(self.ctl.book.current)
                self.assertEqual((self.runner.state, self.ctl.n_orders), ('hold', 0))


if __name__ == '__main__':
    unittest.main()
