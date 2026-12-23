"""Offline SC packet fixtures. No servo library, serial port or camera."""
import unittest

from agv.task.servo_init_controller import (
    SDKAdapter, ServoCommunicationError, ServoTelemetryStale,
)
from agv.task.servo_snapshot import read_snapshot


# Addresses 40..66. Elbow goal 418, position 411, drive magnitude 120.
BLOCK = [
    1, 0, 1, 162, 0, 0, 0, 150, 1, 0, 0, 0, 0, 0, 0, 0,
    1, 155, 128, 50, 4, 120, 65, 19, 0, 0, 0,
]


class ReadOnlyPacket:
    def __init__(self):
        self.port = object()
        self.calls = []
        self.data = {i: list(BLOCK) for i in range(1, 6)}
        self.after = lambda axis: None
        self.status = (0, 0)

    def readTxRx(self, port, axis, address, size):
        self.calls.append((port, axis, address, size))
        self.after(axis)
        return (self.data[axis],) + self.status


class ServoSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.packet = ReadOnlyPacket()
        self.sdk = SDKAdapter(self.packet, self.packet.port)
        self.now = 1.0
        self.owned = True

    def read(self, deadline=1.35, exclusive=None):
        return read_snapshot(self.sdk, exclusive or (lambda: self.owned),
                             lambda: self.now, deadline)

    def test_one_read_per_servo_preserves_direction_bits_and_axis_ids(self):
        self.packet.data[1] = bytes(BLOCK)
        self.packet.data[2] = bytearray(BLOCK)
        self.packet.data[5][16:18] = [2, 19]
        self.packet.data[5][26] = 1
        rows = self.read()
        self.assertEqual(self.packet.calls,
                         [(self.packet.port, i, 40, 27) for i in range(1, 6)])
        self.assertEqual(set(rows), {1, 2, 3, 4, 5})
        self.assertEqual(rows[3], dict(position=411, goal=418, speed=150,
                                       torque=1, fault=0, moving=0, drive=1144,
                                       voltage=65, temperature=19, pending=0,
                                       speed_now=32818))
        self.assertEqual(rows[5]['position'], 531)
        self.assertEqual(rows[5]['moving'], 1)

    def test_bad_packet_or_status_stops_scan_immediately(self):
        for data in (None, BLOCK[:-1], BLOCK + [0], [True] + BLOCK[1:],
                     BLOCK[:-1] + [-1], [256] + BLOCK[1:], ['1'] + BLOCK[1:]):
            with self.subTest(data=data):
                self.packet.data[3] = data
                self.packet.calls.clear()
                with self.assertRaises(ServoCommunicationError):
                    self.read()
                self.assertEqual(len(self.packet.calls), 3)
        for status in ((-3, 0), (0, 32), (False, 0), (0, 0.0)):
            with self.subTest(status=status):
                self.packet.calls.clear()
                self.packet.status = status
                with self.assertRaises(ServoCommunicationError):
                    self.read()
                self.assertEqual(len(self.packet.calls), 1)

    def test_invalid_sc_values_and_pending_or_faulted_axis_are_rejected(self):
        for offset, value in ((0, 2), (2, 4), (6, 4), (16, 4), (20, 8),
                              (24, 1), (25, 32), (26, 2)):
            with self.subTest(offset=offset):
                self.packet.data[4] = list(BLOCK)
                self.packet.data[4][offset] = value
                with self.assertRaises(ServoCommunicationError):
                    self.read()

    def test_lost_owner_or_latched_recovery_prevents_reads(self):
        for owned, recovery in ((False, False), (True, True)):
            self.owned = owned
            self.sdk.recovery_required = recovery
            with self.assertRaises(ServoCommunicationError):
                self.read()
        self.assertFalse(self.packet.calls)

    def test_lost_ownership_at_last_axis_invalidates_whole_snapshot(self):
        def lose_owner(axis):
            if axis == 5:
                self.owned = False
        self.packet.after = lose_owner
        with self.assertRaises(ServoCommunicationError):
            self.read()

    def test_changed_port_latch_or_io_error_prevents_next_request(self):
        def disconnect(axis):
            raise OSError('disconnected')

        for event in (disconnect, lambda i: setattr(self.sdk, 'port', object()),
                      lambda i: setattr(self.sdk, 'recovery_required', True)):
            with self.subTest(event=event):
                self.packet.calls.clear()
                self.sdk = SDKAdapter(self.packet, self.packet.port)
                self.packet.after = event
                with self.assertRaises(ServoCommunicationError):
                    self.read()
                self.assertEqual(len(self.packet.calls), 1)

    def test_invalid_or_expired_budget_stops_before_io(self):
        for deadline in (None, True, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                self.read(deadline)
        with self.assertRaises(ServoTelemetryStale):
            self.read(self.now)
        self.assertFalse(self.packet.calls)

    def test_slow_ownership_checks_count_against_deadline(self):
        def slow_check():
            self.now += .2
            return True
        with self.assertRaises(ServoTelemetryStale):
            self.read(exclusive=slow_check)
        self.assertEqual(len(self.packet.calls), 5)
        self.now = 1.
        self.packet.calls.clear()
        with self.assertRaises(ServoTelemetryStale):
            self.read(1.1, exclusive=slow_check)
        self.assertFalse(self.packet.calls)

    def test_clock_anomaly_or_late_reply_stops_without_retry(self):
        for when, deadline in ((1.35, 1.35), (1.5, 30), (0.9, 2),
                               (float('nan'), 2)):
            with self.subTest(when=when):
                self.now = 1.0
                self.packet.calls.clear()
                self.packet.after = lambda axis: setattr(self, 'now', when)
                with self.assertRaises(ServoTelemetryStale):
                    self.read(deadline)
                self.assertEqual(len(self.packet.calls), 1)
