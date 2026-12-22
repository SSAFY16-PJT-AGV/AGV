"""Offline model of the N02 slot 4 lift probe, physical-1 only. Python 3.6+.

No torque, speed, gripper, camera-angle or chassis commands. Offline CLI only.
Encoder movement and a projected marker shift do not prove force,
clearance, depth, stable pickup or a physical stop.
"""
import argparse
import math
import sys
import time

START = (356, 499)
TARGET = 366
# Reflected shoulder on this build. Nominal JETANK geometry and a diagnostic
# fit from physical-1 arm_visual_metric_calibration.json. The latter was fit
# at q2 >= 435. Both estimates are extrapolations, never clearance evidence.
MODELS = ((160., 0., 0.), (134.9885, -3.74096, -7.50968))
TICK = math.pi / 850.


def tip(q2, q3, model):
    length, shoulder, elbow = model
    a = math.radians(90 + shoulder) + (q2 - 512) * TICK
    b = a + math.radians(elbow - 90) + (q3 - 512) * TICK
    return (90 * math.cos(a) + length * math.cos(b),
            90 * math.sin(a) + length * math.sin(b))


def displacements(q2, q3):
    result = []
    for model in MODELS:
        x, z = tip(START[0], START[1], model)
        u, v = tip(q2, q3, model)
        result.append((u-x, v-z))
    return result


def follow(q2):
    """Bounded integer inverse solution at measured q2, minimax depth drift."""
    if type(q2) is not int or not START[0] <= q2 <= TARGET:
        raise ValueError('outside N02 probe')
    candidates = []
    for q3 in (499, 498, 497):
        d = displacements(q2, q3)
        if all(abs(x) <= .45 and z >= 0 for x, z in d):
            candidates.append((max(abs(x) for x, z in d), q3))
    return min(candidates)[1]


def visual_rise(before, after, shifts):
    if not before or len(after) != 2 or len(shifts) != 2:
        return False
    heights = []
    for marker, shift in zip(after, shifts):
        if not marker or not shift or max(map(abs, shift)) > 4:
            return False
        dx, dy = shift
        x, y, side = marker
        height = before[1] - y + dy
        if not (7 <= height <= 78 and abs(x-before[0]-dx) <= 10
                and abs(side-before[2]) <= 12):
            return False
        heights.append(height)
    return abs(heights[0] - heights[1]) <= 4


class Abort(RuntimeError):
    pass


def check(ok, reason):
    if not ok:
        raise Abort(reason)


def position(rows):
    return tuple(rows[i]['position'] for i in (2, 3))


def goals(rows):
    return tuple(rows[i]['goal'] for i in (2, 3))


def valid(rows, expected, initial=False):
    check(goals(rows) == expected, 'changed_goal')
    for i, speed in enumerate((0, 20, 20, 20, 75), 1):
        r = rows[i]
        check(r['torque'] == int(i != 1) and r['speed'] == speed and
              r['fault'] == 0 and r['voltage'] > 55 and r['moving'] in (0, 1),
              'axis_state_%d' % i)
        if initial or i not in (2, 3):
            check(not r['moving'], 'unexpected_motion_%d' % i)
        limit = (80, 185, 110, 80, 80)[i-1]
        check(0 <= r['drive'] <= 2047 and (r['drive'] & 1023) < limit,
              'drive_limit')
        if initial and i in (2, 3):
            check((r['drive'] & 1023) <= 30, 'preload')
    check(728 <= rows[1]['position'] <= 731 and
          abs(rows[1]['position'] - rows[1]['goal']) <= 1 and
          rows[4]['position'] in (463, 464, 465) and rows[4]['goal'] == 464 and
          756 <= rows[5]['position'] <= 761 and rows[5]['goal'] == 757,
          'fixed_axis_changed')
    a, b = position(rows)
    if initial:
        check((a, b) == START, 'changed_start')
    else:
        check(355 <= a <= 367 and 496 <= b <= 500 and abs(b-expected[1]) <= 2,
              'path_error')
        check(all(abs(x) <= 1.25 and -1.1 <= z <= 7.9
                  for x, z in displacements(a,b)), 'tip_deviation')


def checked_read(io):
    check(io.live(), 'cancelled')
    start = io.clock()
    rows = io.read()
    check(io.live() and io.clock()-start < .25, 'stale_bus')
    return rows


def hold(io, expected, history):
    """Fresh ownership and goal check before any best-effort hold."""
    # Cancel any outstanding travel even on a STOP request, but only while
    # exclusive access, telemetry and both originally sent goals still match.
    if hasattr(io, 'stopping'):
        io.stopping = True
    r = checked_read(io)
    current = position(r)
    check(goals(r) == expected and 355 <= current[0] <= 367 and
          496 <= current[1] <= 500 and
          all(r[i]['torque'] == 1 and not r[i]['fault'] and
              r[i]['speed'] == 20 for i in (2,3)), 'hold_unavailable')
    if current != expected:
        io.pair(current)
    # The moving bit may lag the hold packet. Never issue another hold or
    # accept a transient. Record every sample, including rejected feedback.
    consecutive = 0
    start = io.clock()
    for _ in range(6):
        io.sleep(.04)
        rows = checked_read(io)
        history.append([round(io.clock()-start,3), position(rows), goals(rows),
                        [rows[i]['moving'] for i in (2,3)],
                        [rows[i]['drive'] & 1023 for i in (2,3)]])
        valid(rows, current)
        check(io.clock()-start < 1.25, 'hold_timeout')
        check((rows[2]['drive'] & 1023) < 110, 'hold_drive')
        stable = all(not rows[i]['moving'] and
                     abs(rows[i]['position']-current[i-2]) <= 1 for i in (2,3))
        consecutive = consecutive + 1 if stable else 0
        if consecutive == 3:
            return position(rows), current
    raise Abort('hold_unconfirmed')


def trial(io, execute=False):
    """One bounded target, q3 follows only *observed* upward q2 progress."""
    first = checked_read(io)
    initial = goals(first)
    check(initial in ((355,498), (355,499)), 'unexpected_initial_goals')
    valid(first, initial, True)
    for _ in range(2):
        io.sleep(.055)
        valid(checked_read(io), initial, True)
    for _ in range(2):
        check(io.frame(), 'target_view')
        valid(checked_read(io), initial, True)
    result = dict(status='ready', grasp_verified=False, hold_readback=False,
                  motion_attempted=False, trace=[], hold_trace=[], peak_drive=0,
                  follow_started=False, initial=initial)
    if execute is not True:
        return result
    expected = (TARGET, follow(START[0]))
    try:
        check(io.live(), 'cancelled')
        started = progress = io.clock()
        best = START[0]
        result.update(motion_attempted=True, status='timeout')
        io.pair(expected)
        resistance = settled = None
        while io.clock()-started < 1.1:
            rows = checked_read(io)
            now = io.clock()
            a, b = position(rows)
            load = rows[2]['drive'] & 1023
            moving = rows[2]['moving']
            result['trace'].append([round(now-started,3), a,b,goals(rows),moving,
                                    load,rows[3]['drive'] & 1023])
            result['peak_drive'] = max(result['peak_drive'], load)
            valid(rows, expected)
            check(now-started < 1.1, 'timeout')
            check(best-a <= 1, 'reverse')
            if a > best:
                best, progress = a, now
            if not moving and load >= 110:
                if resistance is None:
                    resistance = now
                if now - resistance >= .13:
                    raise Abort('resistance')
            else:
                resistance = None
            if now-progress >= .34:
                raise Abort('partial' if best >= 358 else 'no_progress')
            desired = follow(min(TARGET, best))
            if desired != expected[1] and resistance is None:
                check(io.live(), 'cancelled')
                expected = (TARGET, desired)
                io.pair(expected)
                result['follow_started'] = True
                settled = None
            elif (a >= TARGET-1 and abs(b-desired) <= 1 and not moving
                  and not rows[3]['moving'] and load < 110):
                if settled is not None and now-settled >= .05:
                    result['status'] = 'reached'
                    break
                if settled is None:
                    settled = now
            else:
                settled = None
            io.sleep(.035)
    except (Exception, KeyboardInterrupt) as e:
        result['status'] = str(e) or type(e).__name__
    finally:
        if result['motion_attempted']:
            try:
                result['final'], result['held_goals'] = hold(io, expected, result['hold_trace'])
                result['hold_readback'] = True
                if result['status'] == 'reached' and result['final'][0] < TARGET-1:
                    result['status'] = 'rebound'
            except (Exception, KeyboardInterrupt) as e:
                result['hold_error'] = str(e) or type(e).__name__
    return result


def send_pair(group_type, port, packet, values):
    check(len(values) == 2 and all(type(x) is int for x in values)
          and 355 <= values[0] <= 367 and 496 <= values[1] <= 500, 'pair_range')
    group = group_type(port, packet, 42, 2)
    try:
        for i,v in zip((2,3), values):
            check(group.addParam(i, [v >> 8, v & 255]), 'pair_encode')
        check(group.txPacket() == 0, 'pair_transmit')
    finally:
        group.clearParam()


def check_packet(group):
    # Run the actual SDK packet builder on a detached recorder.
    class Recorder:
        def __init__(self):
            self.calls = []

        def syncWriteTxOnly(self, port, addr, size, data, length):
            self.calls.append((port,addr,size,list(data),length))
            return 0

    sink = Recorder()
    send_pair(group, None, sink, (366,497))
    check(sink.calls == [(None,42,2,[2,1,110,3,1,241],6)], 'packet_mismatch')


def background_shift(before, after):
    import cv2
    # Match only the shelf lip and stationary uprights below the product.
    template = cv2.cvtColor(before[485:670,80:925], cv2.COLOR_BGR2GRAY)
    scene = cv2.cvtColor(after[455:700,50:955], cv2.COLOR_BGR2GRAY)
    if template.std() < 4 or scene.std() < 4:
        return None
    score = cv2.matchTemplate(scene, template, cv2.TM_CCOEFF_NORMED)
    _, peak, _, (x,y) = cv2.minMaxLoc(score)
    return (x-30, y-30) if peak > .94 else None


class Field:
    """Read-only snapshot adapter for an injected, exclusively owned bus."""

    clock = staticmethod(time.monotonic)
    sleep = staticmethod(time.sleep)

    def __init__(self, teach, bus, folder):
        self.teach, self.bus, self.folder = teach, bus, folder
        self.stopping = False
        self.deadline = self.clock()+9

    def live(self):
        # read_positions already verifies ownership at both ends of every
        # snapshot. Do not run two more /proc scans for each read.
        if self.bus[0].recovery_required:
            return False
        return self.stopping or (self.clock() < self.deadline
                                 and not (self.folder.parent/'STOP').exists())

    def read(self):
        return self.teach.read_positions(*self.bus)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    for a in range(START[0],TARGET+1):
        b = follow(a)
        print(a,b,[(round(x,2),round(z,2)) for x,z in displacements(a,b)])
    return 0


if __name__ == '__main__':
    sys.exit(main())
