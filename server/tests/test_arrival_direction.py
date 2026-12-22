"""Check stop evidence against the ordered approach, including the run 015 reversal."""
import unittest

from server.charge_trip import ChargeMission
from server.empty_trip import MAP


class ArrivalDirectionTests(unittest.TestCase):
    def leg(self, heading=.6, goal='N02'):
        m = ChargeMission('12345678abcdef01', [goal])
        m.online = True
        origin = dict(robot_session='physical-test', map_id=MAP, ts=1., last_node='N01',
                      status='IDLE', seq=None, error=None, rejected=None, carrying=None, task=None,
                      edge=None, next_node=None, pose=dict(x=466., y=148., th=heading, src='node'),
                      order_id=None, released_until=None)
        m.telemetry('state', origin, 1.)
        order = m.start('이동', 1.1)
        msg = dict(origin, ts=2., seq=1, order_id=order['order_id'], released_until=goal,
                   last_node=goal, pose=dict(x=343., y=868., th=.5, src='node'), dir='rev')
        return m, msg

    def test_recorded_015_reversal_blocks_completion_even_if_stop_event_arrived(self):
        # Field 015 S2: final projection was forward, then the vehicle
        # relocalized on the destination colour travelling the opposite way.
        for moving in (True, False):
            with self.subTest(moving=moving):
                m, msg = self.leg()
                m.telemetry('state', dict(msg, ts=1.6, last_node='N03', next_node='N02',
                            edge=['N03', 'N02'], status='MOVING', dir='fwd', progress=1.,
                            pose=dict(x=343., y=868., th=-179.5, src='interp')), 1.6)
                if moving:
                    msg.update(status='MOVING', pose=dict(x=261.8, y=867.3, th=.5, src='interp'))
                    # The moving sample lacks an edge and progress. Reject the
                    # malformed estimate without inferring actual reverse travel.
                    with self.assertRaisesRegex(ValueError, 'invalid projection'):
                        m.telemetry('state', msg, 2.)
                    self.assertEqual((m.phase, m.waiting, m.received), ('TO_N02', None, 1.6))
                    self.assertFalse(m.stops)
                    continue
                m.telemetry('event', dict(msg, type='rear_clear', event_id='end',
                                          stopped_at='N02'), 1.9)
                with self.assertRaisesRegex(ValueError, 'off_route'):
                    m.telemetry('state', msg, 2.)
                self.assertEqual((m.phase, m.waiting, m.received), ('FAILED', None, 1.6))
                self.assertEqual(m.last['last_node'], 'N03')
                self.assertFalse(m.stops)
                row = m.frame(2.)['robots'][0]
                self.assertEqual((row['status'], row['node'], row['position'], row['plan']),
                                 ('ERROR', None, None, []))

    def test_direction_is_derived_from_route_in_both_directions(self):
        for heading, valid, wrong in ((.6, 'fwd', 'rev'), (-179.9, 'rev', 'fwd')):
            with self.subTest(heading=heading):
                m, msg = self.leg(heading)
                m.telemetry('state', dict(msg, dir=valid), 2.)
                self.assertEqual(m.waiting, 2.)
                m, msg = self.leg(heading)
                with self.assertRaisesRegex(ValueError, 'off_route'):
                    m.telemetry('state', dict(msg, dir=wrong), 2.)

    def test_interpolation_cannot_count_as_a_confirmed_stop(self):
        m, msg = self.leg()
        msg.update(dir='fwd', pose=dict(x=343., y=868., th=-179.5, src='interp'))
        with self.assertRaisesRegex(ValueError, 'off_route'):
            m.telemetry('state', msg, 2.)
        self.assertEqual((m.phase, m.waiting), ('FAILED', None))
        m.telemetry('event', dict(msg, type='rear_clear', event_id='late', stopped_at='N02'), 2.1)
        self.assertFalse(m.stops)

    def test_parking_in_a_spur_does_not_require_mainline_direction(self):
        m, msg = self.leg(goal='D02')
        msg['pose'] = dict(src='node', x=m.geom.nodes['D02'][0], y=m.geom.nodes['D02'][1])
        m.telemetry('state', msg, 2.)
        self.assertEqual(m.waiting, 2.)
