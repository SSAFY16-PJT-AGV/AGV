"""Persistent field control. No receiver or network required."""
import tempfile
import time
import unittest
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server.field_station import FieldStation
from server.empty_trip import MAP


class StationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.station = s = FieldStation(self.path, '0123456789abcdef', choose=True)
        s.link = True
        self.packets = []
        def publish(topic, payload, **kw):
            self.packets.append((topic, payload))
            return SimpleNamespace(rc=0)
        s.client = SimpleNamespace(publish=publish)
        self.now = time.monotonic()
        s.watchers[1] = self.now
        s.receive('conn', 'online', self.now)
        self.idle = dict(robot_session='abc0123456789def', map_id=MAP, ts=1, order_id=None,
                         seq=None, released_until=None, status='IDLE', last_node='D07',
                         edge=None, next_node=None, error=None, rejected=None, task=None,
                         carrying=None, pose=dict(x=0., y=508., th=0., src='start'),
                         obs_id=0, hold_ready=True)
        s.receive('state', self.idle, self.now)

    def test_no_default_motion_or_expiry(self):
        s = self.station
        s.tick(self.now+36000)
        self.assertTrue(s.link and s.running)
        self.assertIsNone(s.m.order)
        with self.assertRaises(ValueError):
            s.submit('이동')
        self.assertFalse(self.packets)

    def test_physical_order_automatically_uses_checked_patch_route(self):
        from server.patch_route_orders import mapped_leg
        with patch('server.charge_trip.mapped_leg', wraps=mapped_leg) as lookup:
            order = self.station.submit('이동 N04')
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(order['nodes'], ['D07', 'N07', 'N01', 'J02', 'J03', 'N04'])
        self.assertEqual(order['released_until'], 'N04')
        self.assertEqual(json.loads(self.packets[-1][1]), order)

    def test_route_table_disagreement_blocks_order_before_publish(self):
        with patch('mapping.patch_routes.PatchRoutes.route', return_value={
                'path': ['N07', 'N02'], 'edges': ['E11~r']}):
            with self.assertRaisesRegex(ValueError, 'disagrees'):
                self.station.submit('이동 N04')
        self.assertFalse(self.packets)
        self.assertFalse((self.path / 'submitted.json').exists())
        self.assertFalse(self.station.m.sent)

    def test_missing_route_data_blocks_order_before_publish(self):
        with patch('server.patch_route_orders.PatchRoutes', side_effect=FileNotFoundError('missing')):
            with self.assertRaisesRegex(ValueError, 'unavailable or invalid'):
                self.station.submit('이동 N04')
        self.assertFalse(self.packets)
        self.assertFalse((self.path / 'submitted.json').exists())
        self.assertFalse(self.station.m.sent)

    def test_missing_spur_exit_cannot_consume_first_order(self):
        station = self.station
        with self.assertRaisesRegex(ValueError, 'exit'):
            station.submit('이동 ' + station.m.map.spur_parent(self.idle['last_node']))
        self.assertFalse(self.packets)
        self.assertFalse((self.path / 'submitted.json').exists())
        self.assertEqual(station.m.phase, 'READY')
        self.assertFalse(station.m.sent)
        self.assertEqual(station.submit('이동 N01')['released_until'], 'N01')

    def test_hold_and_close_are_separate(self):
        s = self.station
        order = s.submit('이동 N03')
        self.assertEqual(order['released_until'], 'N03')
        s.operator_stop()
        s.operator_stop()
        self.assertEqual(s.m.phase, 'HOLDING')
        s.tick(self.now+36000)
        self.assertTrue(s.link and s.running)
        self.assertFalse(s.shutdown_requested.is_set())
        self.assertEqual([t.split('/')[-1] for t, p in self.packets], ['order', 'hold'])
        with self.assertRaises(ValueError):
            s.submit('이동 N05')
        with self.assertRaises(ValueError):
            s.submit('초기화')
        s.submit('서버 종료')
        self.assertTrue(s.shutdown_requested.is_set())

    def test_no_orders_without_stop_subscription(self):
        s = self.station
        s.receive('state',dict(self.idle, ts=2, hold_ready=False),self.now+.001)
        with self.assertRaises(ValueError):
            s.submit('이동 N04')
        self.assertFalse(self.packets)

    def test_first_order_uncertain_sends_hold_and_does_not_retry(self):
        s = self.station
        def uncertain(topic,payload,**kwargs):
            self.packets.append(topic)
            if topic.endswith('/order'):
                raise OSError('unknown delivery')
            return SimpleNamespace(rc=0)
        s.client.publish = uncertain
        with self.assertRaises(ValueError):
            s.submit('이동 N03')
        self.assertTrue(s.link and s.running)
        self.assertEqual(s.m.phase, 'HOLDING')
        self.assertEqual(self.packets,[s.base+'order',s.base+'hold'])

    def test_log_write_failure_blocks_dispatch_and_keeps_service(self):
        s = self.station
        (self.path/'submitted.json').touch()
        with self.assertRaises(OSError):
            s.submit('이동 N03')
        self.assertFalse(s.m.sent)
        self.assertTrue(s.link and s.running)
        self.assertFalse(self.packets)

    def test_reset_requires_offline_and_fresh_receiver(self):
        s = self.station
        s.submit('이동 N03')
        s.receive('conn','offline',self.now)
        self.assertEqual(s.m.phase,'RECOVERY')
        s.submit('초기화')
        self.assertEqual(s.m.phase,'WAIT')
        s.receive('conn','online',self.now)
        s.receive('state',self.idle,self.now)
        self.assertFalse(s.m.sent)
        with self.assertRaises(ValueError):
            s.submit('이동 N05')
        self.assertEqual(len(self.packets),1)
        s.receive('state',dict(self.idle, robot_session='1123456789abcdef'),self.now)
        self.assertEqual(s.submit('이동 N05')['released_until'],'N05')
        self.assertEqual(len(self.packets),2)
