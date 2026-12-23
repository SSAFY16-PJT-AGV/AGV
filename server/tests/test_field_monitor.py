"""Run the integrated station with a local recording publisher and no hardware."""
import json
import time
import unittest
from unittest.mock import patch

from server.field_monitor import FieldMonitor
from server.integrated_station import IntegratedStation
from server.tests import test_field_station as fixtures


class MonitorDriveTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.StationTests()
        self.addCleanup(case.doCleanups)
        with patch.object(fixtures, 'FieldStation', IntegratedStation):
            case.setUp()
        self.station = station = case.station
        self.published = case.packets
        self.monitor = station.view = FieldMonitor(0)
        self.start = time.monotonic()
        self.packet = station.m.frame(self.start)
        self.monitor.accept(self.packet, self.start, self.packet['sent_at'])
        self.order = station.submit('이동 N01')
        self.phase = station.m.phase

    def topics(self):
        return [topic.rsplit('/', 1)[-1] for topic, _ in self.published]

    def test_frame_arriving_during_tick_keeps_the_order_and_status_live(self):
        tick = self.start + .093
        packet = dict(self.packet, sent_at=self.packet['sent_at'] + .093)
        # The reader advances one Windows clock tick after the watchdog samples now.
        self.monitor.accept(packet, tick + .016, packet['sent_at'] + .003)
        with patch('server.field_monitor.time') as clock:
            clock.monotonic.return_value = tick + .016
            self.station.tick(tick)
            self.assertEqual(self.topics(), ['order'])
            self.assertEqual(self.station.m.phase, self.phase)
            self.assertIs(self.monitor.latest(tick), packet)
            with patch('server.empty_trip.time.monotonic', return_value=tick):
                self.assertTrue(self.station.status_snapshot()['editor'])

    def test_recheck_must_not_authorize_future_or_expired_data(self):
        with patch('server.field_monitor.time') as clock:
            for actual in (self.start - .01, self.start + .61):
                clock.monotonic.return_value = actual
                self.assertIsNone(self.monitor.latest(self.start - .02))

    def test_duplicate_or_older_frame_cannot_move_the_expiry(self):
        wall = self.packet['sent_at']
        self.monitor.accept(dict(self.packet, sent_at=wall - .3), self.start + .1, wall + .1)
        self.station.tick(self.start + .477)
        self.assertEqual(self.topics(), ['order'])
        self.monitor.accept(dict(self.packet), self.start + .5, wall + .49)
        self.station.tick(self.start + .605)
        self.assertEqual(self.topics(), ['order', 'hold'])

    def test_silence_stops_once_even_if_monitor_then_recovers(self):
        for delta in (.1, .3, .477, .599):
            self.station.tick(self.start + delta)
            self.assertEqual(self.topics(), ['order'])
        self.station.tick(self.start + .601)
        self.assertEqual(self.station.m.phase, 'HOLDING')
        self.assertEqual(self.station.m.reason, 'stale editor feed')
        payload = json.loads(self.published[-1][1])
        self.assertEqual(payload['order_id'], self.order['order_id'])
        self.assertEqual(payload['robot_session'], self.station.m.device)
        self.station.tick(self.start + .8)
        packet = dict(self.packet, sent_at=self.packet['sent_at'] + 1)
        self.monitor.accept(packet, self.start + 1, packet['sent_at'])
        self.station.tick(self.start + 1)
        self.assertEqual(self.topics(), ['order', 'hold'])
        self.assertEqual(self.station.m.phase, 'HOLDING')

    def test_bad_messages_do_not_revoke_or_renew_a_valid_frame(self):
        wall = self.packet['sent_at']
        late = json.dumps(dict(self.packet, sent_at=wall - 1))
        foreign = json.dumps(dict(self.packet, map_id='foreign'))

        def incoming():
            yield 'not JSON'
            yield late
            yield foreign
            self.station.tick(self.start + .48)
            self.assertEqual(self.topics(), ['order'])
            self.station.tick(self.start + .601)
            self.assertEqual(self.topics(), ['order', 'hold'])
            raise OSError('socket closed')

        with patch('server.field_monitor.connect') as connect, \
                patch.object(self.monitor.closed, 'wait', side_effect=lambda _: self.monitor.closed.set()):
            connect.return_value.__enter__.return_value.recv.side_effect = incoming()
            self.monitor._read()
        self.assertEqual(self.station.m.phase, 'HOLDING')

    def test_socket_close_revokes_the_monitor_before_next_tick(self):
        with patch('server.field_monitor.connect') as connect, \
                patch.object(self.monitor.closed, 'wait', side_effect=lambda _: self.monitor.closed.set()):
            connect.return_value.__enter__.return_value.recv.side_effect = OSError('socket closed')
            self.monitor._read()
        self.station.tick(self.start + .02)
        self.assertEqual(self.topics(), ['order', 'hold'])

    def test_broker_loss_is_immediate_even_with_a_fresh_monitor(self):
        self.station.link = False
        self.station.tick(self.start + .01)
        self.assertEqual((self.station.m.phase, self.station.m.reason), ('STOP', 'lost broker'))

    def test_receiver_offline_cannot_resume_the_same_order(self):
        self.station.receive('conn', 'offline', self.start + .01)
        self.assertEqual(self.station.m.phase, 'RECOVERY')
        self.station.receive('conn', 'online', self.start + .02)
        self.station.tick(self.start + .03)
        self.assertEqual(self.station.m.phase, 'RECOVERY')
        self.assertEqual(self.topics(), ['order'])
