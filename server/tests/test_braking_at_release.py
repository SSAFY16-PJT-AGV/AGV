"""Braking reports at a camera stop, including the field run 047 wire sequence."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
import unittest

from server.charge_trip import ChargeMission, MAP
from server.field_station import FieldStation


class BrakingAtReleaseTests(unittest.TestCase):
    def leg(self, intermediate=False):
        stops = ['N04'] if not intermediate else ['N05', 'N04']
        m = ChargeMission('4b4d6e21fe48307b', stops)
        m.receiver_connection(True, 0.)
        start = dict(ts=0., map_id=MAP, robot_session='test', order_id=None, seq=None,
                     released_until=None, error=None, rejected=None, carrying=None, task=None,
                     status='IDLE', last_node='N08', edge=None, next_node=None, dir='fwd',
                     progress=None, pose=dict(x=1834., y=508., th=92.2, src='node'),
                     obs_id=0, hold_ready=True)
        m.telemetry('state', start, 0.)
        order = m.start('이동', .1)
        self.assertEqual(order['nodes'], ['N08', 'N05', 'N04'])
        scope = dict(robot_session='test', map_id=MAP, order_id=order['order_id'], seq=1)
        m.telemetry('obs', dict(scope, obs_id=1, type='turn', kind='uturn', cmd='right'), 1.)
        if not intermediate:
            m.telemetry('obs', dict(scope, obs_id=2, type='patch', color='green'), 2.)
        node, nxt, color, number = (('N05', 'N04', 'green', 2) if intermediate
                                    else ('N04', 'J03', 'purple', 3))
        observation = dict(scope, obs_id=number, type='patch', color=color)
        moving = dict(start, **scope)
        moving.update(ts=3., status='MOVING', released_until=node, obs_id=number, dir='rev',
                      last_node=node, edge=[node, nxt], next_node=nxt, pose=None, braking_at=node)
        return m, observation, moving

    def test_047_no_pose_braking_keeps_approach_until_actual_stop(self):
        for intermediate in (False, True):
            for state_first in (False, True):
                with self.subTest(intermediate=intermediate, state_first=state_first):
                    m, obs, moving = self.leg(intermediate)
                    reports = [('obs', obs), ('state', moving)]
                    for kind, msg in (reversed(reports) if state_first else reports):
                        m.telemetry(kind, msg, 3.)
                    m.telemetry('state', dict(moving, ts=3.1), 3.1)
                    self.assertEqual(m.phase, 'TO_' + moving['braking_at'])
                    self.assertEqual(m.route_check['verdict'], 'verified')
                    self.assertEqual(m.route_index, m.release_index - 1)
                    self.assertEqual(m.release, 1)
                    self.assertIsNone(m.waiting)
                    self.assertFalse(m.stops)
                    stopped = dict(moving, ts=3.2, status='WAITING' if intermediate else 'IDLE',
                                   edge=None, next_node=None)
                    del stopped['braking_at']
                    m.telemetry('state', stopped, 3.2)
                    self.assertEqual(m.waiting, 3.2)
                    self.assertFalse(m.stops)
                    m.telemetry('event', dict(obs, type='rear_clear', event_id='stop',
                                              stopped_at=moving['braking_at']), 3.3)
                    self.assertEqual(m.stops, {1: 3.3})

    def test_braking_cannot_hide_contradictory_position_or_stale_observation(self):
        for invalid in (dict(braking_at=None), dict(braking_at='N05'), dict(dir='fwd'),
                        dict(dir=None), dict(edge=None), dict(edge=['N05', 'N04']),
                        dict(next_node='N05', edge=['N04', 'N05']), dict(obs_id=2),
                        dict(obs_id=0), dict(pose=dict(src='node', x=0., y=0.))):
            with self.subTest(invalid=invalid):
                m, obs, moving = self.leg()
                m.telemetry('obs', obs, 2.9)
                m.telemetry('state', dict(moving, **invalid), 3.)
                self.assertEqual(m.phase, 'HOLDING')
                self.assertIsNone(m.waiting)

    def test_late_observation_must_actually_confirm_the_braking_patch(self):
        m, obs, moving = self.leg()
        m.telemetry('state', moving, 3.)
        self.assertEqual(m.phase, 'TO_N04')
        self.assertIsNone(m.waiting)
        m.telemetry('obs', dict(obs, color='green'), 3.1)
        self.assertEqual(m.phase, 'HOLDING')

    def test_braking_after_stop_evidence_still_fails_closed(self):
        m, obs, moving = self.leg()
        m.telemetry('obs', obs, 2.8)
        m.telemetry('event', dict(obs, type='rear_clear', event_id='stop', stopped_at='N04'), 2.9)
        m.telemetry('state', moving, 3.)
        self.assertEqual(m.phase, 'HOLDING')
        self.assertFalse(m.stops)

    def test_forward_stop_does_not_publish_hold_or_park_early(self):
        with TemporaryDirectory() as folder:
            station = FieldStation(Path(folder), '0123456789abcdef', choose=True)
            station.link = True
            station.client = Mock()
            station.client.publish.return_value.rc = 0
            station.watchers['editor'] = station.started = 1.
            m = station.m
            station.receive('conn', 'online', 0.)
            initial = dict(ts=0., robot_session='test', map_id=MAP, order_id=None, seq=None,
                           released_until=None, status='IDLE', last_node='D07', next_node=None,
                           edge=None, error=None, rejected=None, carrying=None, task=None,
                           pose=dict(src='start', x=0., y=508., th=0.), obs_id=0, hold_ready=True)
            station.receive('state', initial, 0.)
            m.prepare(['N01'])
            order = m.start(m.command, .1)
            scope = dict(robot_session='test', map_id=MAP, order_id=order['order_id'], seq=1)
            station.receive('obs', dict(scope, obs_id=1, type='turn', kind='spur_out', cmd='left'), .5)
            station.receive('obs', dict(scope, obs_id=2, type='patch', color='orange'), .8)
            braking = dict(initial, **scope)
            braking.update(ts=1., status='MOVING', obs_id=2, last_node='N01', dir='fwd',
                           next_node='J02', edge=['N01','J02'], progress=None, pose=None,
                           braking_at='N01', released_until='N01')
            station.receive('state', braking, 1.)
            station.tick(1.)
            self.assertEqual(m.phase, 'TO_N01')
            self.assertNotIn('J02', m.frame(1.)['robots'][0]['plan'])
            stationary = dict(braking, ts=1.1, status='IDLE', next_node=None, edge=None,
                              pose=dict(src='node', x=466., y=148., th=.6))
            del stationary['braking_at']
            station.receive('state', stationary, 1.1)
            station.tick(1.1)
            self.assertEqual(m.phase, 'TO_N01')
            station.receive('event', dict(scope, type='rear_clear', event_id='stop', stopped_at='N01'), 1.2)
            station.tick(1.2)
            self.assertEqual(m.phase, 'PARKED')
            station.client.publish.assert_not_called()
