"""Exercise the station interlock via real controllers and a memory-only link."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from agv import robotcfg
from agv.link import FakeLink, LinkController
from agv.nav import NavMap, Navigator
from agv.nav.navigator import ConfirmedStart, ConfirmedWestStart
from agv.runner import ExploreRunner
from field02.station_checks import assert_order
from server.charge_trip import RAW, plan_trip


SESSION = '1234567890abcdef'


class StationChecksTests(unittest.TestCase):
    def setUp(self):
        clock = patch('agv.nav.navigator.time', SimpleNamespace(monotonic=lambda: 10.))
        clock.start()
        self.addCleanup(clock.stop)

    def prepare(self, west=False):
        entry, proof_type = ('E6', ConfirmedWestStart) if west else ('E7~r', ConfirmedStart)
        proof = proof_type('physical-2', 'N06', entry, uuid.uuid4().hex,
                           ('b' if west else 'a') * 64, True, True, True, 10.)
        self.nav = Navigator.from_confirmed_start(NavMap(RAW), proof)
        self.link = FakeLink('physical-2')
        self.link.hold_ready = True
        self.link.publish_observation = Mock(return_value=True)
        self.runner = ExploreRunner(robotcfg.resolve(robot='physical-2').cfg, Mock(),
                                    explorer=self.nav, robot_id='physical-2')
        self.ctl = LinkController(self.link, self.nav, RAW, start_node='N06')
        self.ctl.station_session = SESSION
        self.ctl.attach(self.runner)
        self.ctl.step(1.)
        self.assertIsNone(assert_order(self.ctl))
        self.order = plan_trip(SESSION, 'N06', entry, ['N03'])[1]

    def command(self, order):
        self.link.send(order)
        self.ctl.step(1.2)

    def pivot(self):
        self.prepare()
        self.command(self.order)
        self.assertEqual(assert_order(self.ctl), self.order)

    def follow(self):
        self.runner._rejoin(SimpleNamespace(patch_fracs={}), 160.)
        self.ctl.step(1.5)
        self.assertEqual(assert_order(self.ctl), self.order)

    def arrive(self):
        # Synthetic landmarks only. No assertion about physical arrival.
        self.follow()
        r, nav = self.runner, self.nav
        r.odo += nav.m.edges['E7']['len']
        nav.on_split('left', r.odo)
        r.odo += nav.m.edges['E8']['len']
        nav.on_merge(r.odo)
        r.odo += nav.m.edges['E9']['len']
        nav.on_patch('red', r.odo)
        request = nav.pop_stop()
        r.odo = request['pos']
        self.assertTrue(r.hold(request['reason']))
        self.ctl.step(2.)
        self.assertEqual(assert_order(self.ctl), self.order)
        self.assertTrue(self.ctl.book.finished)

    def test_one_release_with_qos_repeat(self):
        self.pivot()
        self.command(self.order)
        self.assertEqual(assert_order(self.ctl), self.order)
        self.arrive()
        self.link.send(self.order)
        self.ctl.step(2.3)
        self.assertEqual(assert_order(self.ctl), self.order)
        self.assertEqual((self.ctl.n_orders, len(self.link.events)), (1, 1))

    def test_block_another_leg_even_if_ordinary_controller_accepts_it(self):
        self.pivot()
        self.arrive()
        self.link.send(plan_trip('abcdef1234567890', 'N03', 'E9', ['N02'])[1])
        self.ctl.step(2.3)
        self.assertEqual(self.ctl.n_orders, 2)
        with self.assertRaises(ValueError):
            assert_order(self.ctl)

    def test_wrong_orders_and_sessions(self):
        for change in (dict(order_id='abcdef1234567890-transit'), dict(order_id='wrong'),
                       dict(seq=True), dict(seq=2), dict(map_id='mat_ssafy_v2@v0'),
                       dict(nodes=['N06', 'J06', 'J07', 'N03', 'N02']),
                       dict(released_until='J06'), dict(action_at_end={'type': 'pick'}),
                       dict(action_at_end={'type': 'none', 'extra': True})):
            with self.subTest(change=change):
                self.prepare()
                self.command(dict(self.order, **change))
                with self.assertRaises(ValueError):
                    assert_order(self.ctl)

    def test_invalid_turn_or_receiver_latches(self):
        for invalid in ('right', 'recover', 'entry', 'robot', 'disconnect', 'session',
                        'hold', 'rejected', 'order', 'task', 'destination', 'reverse'):
            with self.subTest(invalid=invalid):
                self.pivot()
                if invalid == 'right':
                    self.runner._piv['side'] = 'right'
                elif invalid == 'recover':
                    self.runner._piv['kind'] = 'recover'
                elif invalid == 'entry':
                    self.nav._uturn['came'] = 'E6'
                elif invalid == 'robot':
                    self.link.robot_id = 'physical-1'
                elif invalid == 'disconnect':
                    self.link.disconnect_pending = lambda: True
                elif invalid == 'session':
                    self.ctl.station_session = None
                elif invalid == 'hold':
                    self.ctl._route_hold = True
                elif invalid == 'rejected':
                    self.command(dict(self.order, seq=2))
                elif invalid == 'order':
                    self.ctl.book.current['released_until'] = 'J06'
                elif invalid == 'task':
                    self.ctl._task = {}
                elif invalid == 'destination':
                    self.nav.target = 'N02'
                else:
                    self.runner.state = 'reverse'
                with self.assertRaises(ValueError):
                    assert_order(self.ctl)
                self.runner._piv['side'] = 'left'
                with self.assertRaises(ValueError):
                    assert_order(self.ctl)

    def test_no_skipped_or_second_turn(self):
        self.prepare()
        self.command(self.order)
        self.runner._rejoin(SimpleNamespace(patch_fracs={}), 160.)
        with self.assertRaises(ValueError):
            assert_order(self.ctl)
        self.pivot()
        self.follow()
        self.runner.state = 'pivot'
        self.nav._uturn = dict(came='E7~r', node='N06', edge='E7')
        with self.assertRaises(ValueError):
            assert_order(self.ctl)

    def test_west_rejects_pivot_or_wrong_first_segment(self):
        for invalid in ('pivot', 'wrong_edge', 'early_motion'):
            with self.subTest(invalid=invalid):
                self.prepare(west=True)
                self.command(self.order)
                self.assertEqual(self.runner.state, 'follow')
                if invalid == 'pivot':
                    self.runner.state = 'pivot'
                    self.runner._piv = dict(kind='uturn', side='left')
                    self.nav._uturn = dict(came='E7~r', node='N06', edge='E7')
                elif invalid == 'wrong_edge':
                    self.nav.hyps = [self.nav.hyps[0]._replace(edge='E8')]
                else:
                    self.runner.odo = .1
                with self.assertRaises(ValueError):
                    assert_order(self.ctl)

    def test_abnormal_stop_publish_only_without_polling(self):
        self.pivot()
        self.assertFalse(self.runner.hold('operator_stop'))
        self.runner.stop('operator_stop')
        self.assertEqual(self.runner.step(None, .05), (0., 0.))
        self.link.send(self.order)
        self.link.publish_state(self.ctl.state(1.3))
        state = self.link.states[-1]
        self.assertEqual((state['status'], state['error']), ('ERROR', 'operator_stop'))
        self.assertEqual(len(self.link.inbox), 1)
        self.assertFalse(self.link.events)
        with self.assertRaises(ValueError):
            assert_order(self.ctl)


if __name__ == '__main__':
    unittest.main()
