"""Read five Waveshare SC servos from an already owned, verified SDK bus.

Each 40..66 block is one transaction. The five axes are sampled in sequence.
Deadlines reject late observations but cannot interrupt a blocking SDK call.
"""
import math

from .servo_init_controller import (
    MAX_SNAPSHOT_SECONDS, ServoCommunicationError, ServoTelemetryStale,
)


def _decode(axis, data):
    if (not isinstance(data, (bytes, bytearray, list, tuple)) or len(data) != 27 or
            any(type(b) is not int or not 0 <= b <= 255 for b in data)):
        raise ServoCommunicationError('axis {} malformed SC block'.format(axis))

    def word(address):
        offset = address - 40
        return (data[offset] << 8) | data[offset + 1]

    # Preserve the direction bits on both feedback words.
    row = dict(torque=data[0], goal=word(42), speed=word(46),
               position=word(56), speed_now=word(58), drive=word(60),
               voltage=data[22], temperature=data[23], pending=data[24],
               fault=data[25], moving=data[26])
    if (row['torque'] > 1 or row['moving'] > 1 or row['drive'] > 2047 or
            max(row['position'], row['goal'], row['speed']) > 1023 or
            row['pending'] or row['fault']):
        raise ServoCommunicationError('axis {} invalid feedback {}'.format(axis, row))
    return row


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def read_snapshot(sdk, exclusive, clock, deadline):
    """Return raw fields keyed by axis 1..5 or discard the entire scan.

    Use the monotonic clock's absolute deadline. The caller must still check
    torque, voltage, temperature, drive, speed and pose against its profile.
    """
    if not callable(clock) or not callable(exclusive) or not _finite(deadline):
        raise ValueError('snapshot requires clock, ownership probe and finite deadline')
    last = clock()
    if not _finite(last):
        raise ServoTelemetryStale('invalid snapshot clock')
    end = min(deadline, last + MAX_SNAPSHOT_SECONDS)
    packet, port = sdk.packet, sdk.port

    def check():
        nonlocal last
        now = clock()
        if not _finite(now) or not last <= now < end:
            raise ServoTelemetryStale('SC snapshot expired or clock changed')
        last = now
        if sdk.recovery_required is not False or sdk.packet is not packet or sdk.port is not port:
            raise ServoCommunicationError('SC bus changed or requires recovery')

    def check_owner():
        check()
        if exclusive() is not True:
            raise ServoCommunicationError('SC bus ownership lost')
        check()

    check_owner()
    rows = {}
    for axis in range(1, 6):
        check()
        try:
            data, code, error = packet.readTxRx(port, axis, 40, 27)
        except (OSError, TypeError, ValueError, IndexError) as exc:
            raise ServoCommunicationError('axis {} SC read failed'.format(axis)) from exc
        check()
        if type(code) is not int or type(error) is not int or code or error:
            raise ServoCommunicationError('axis {} SC read status {} {}'.format(axis, code, error))
        rows[axis] = _decode(axis, data)
    check_owner()
    return rows
