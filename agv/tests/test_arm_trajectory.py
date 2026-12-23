"""No hardware. Exercise the actual bounded planner with time-stamped feedback."""
import unittest
from agv.task.arm_trajectory import move_arm, _Monitor


TARGET = (484, 356, 499)


class Rig:
    def __init__(self):
        self.now = 0.
        self.ok = self.owner = True
        self.recovery_required = False
        self.writes = []
        self.log = []
        self.measure = None
        self.after_write = None
        self.latency = .045
        self.rows = {}
        for i, (p, g, v) in enumerate(zip((488, 564, 412, 465, 531),
                                          (484, 563, 411, 465, 532),
                                          (150, 0, 150, 0, 0)), 1):
            self.rows[i] = dict(position=p, goal=g, speed=v, torque=1, voltage=65,
                                drive=75 if i == 1 else 0, moving=0, fault=0,
                                pending=0, temperature=20, speed_now=0)

    def sleep(self, t):
        self.now += t

    def snapshot(self, sdk, exclusive, clock, deadline):
        self.sleep(self.latency)
        for i in (1, 2, 3):
            r = self.rows[i]
            if any(w[:2] == (i, 42) for w in self.writes):
                delta = r['goal'] - r['position']
                r.update(position=r['position'] + max(-5, min(5, delta)),
                         moving=int(abs(delta) > 5), drive=30)
        if self.measure:
            self.measure(self)
        return {i: dict(row) for i, row in self.rows.items()}

    def read_axis(self, axis, clock, deadline):
        return dict(self.rows[axis])

    def write_word(self, i, addr, value, clock, deadline):
        r = self.rows[i]
        self.writes.append((i, addr, value, r['position'], r['goal'], r['moving'], self.now))
        r[{42: 'goal', 46: 'speed'}[addr]] = value
        if self.after_write:
            self.after_write(self)

    def run(self, target=TARGET):
        return move_arm((self, lambda: self.owner), target, lambda: self.ok,
                        record=self.log.append, clock=lambda: self.now, sleep=self.sleep,
                        snapshot=self.snapshot)

    def commands(self):
        return [w for w in self.writes if w[1] == 42]


class ArmTrajectoryTest(unittest.TestCase):
    def setUp(self):
        self.rig = Rig()

    def test_recorded_samples_inhibit_further_goals(self):
        # Reproduce only the observed samples. Subsequent readings are hypothetical.
        for start, goal, p, raw, fault in ((406, 416, 410, 1129, 'progress'),
                                           (410, 418, 411, 1144, 'resistance')):
            monitor = _Monitor(start, 499, 0.)
            row = dict(goal=goal, position=p, moving=0, drive=raw)
            self.assertEqual(monitor.update(row, .09), 'wait')
            self.assertEqual(monitor.update(row, .17), 'wait')
            with self.assertRaisesRegex(RuntimeError, fault):
                monitor.update(row, .5)

    def test_variable_cycle_does_not_accumulate_targets(self):
        for sec in (.085, .15):
            rig = Rig()
            rig.latency = sec
            rig.run()
            self.assertEqual(rig.rows[2]['goal'], 356)
            self.assertTrue(all(abs(w[2] - w[3]) <= 8 for w in rig.commands()))

    def test_ownership_loss_on_late_confirmation_cannot_report_success(self):
        def late(s):
            if s.rows[2]['goal'] == 356 and s.rows[2]['position'] == 356:
                s.ok = False
        self.rig.measure = late
        with self.assertRaises(RuntimeError):
            self.rig.run()

    def test_ownership_loss_on_last_idle_scan_fails_closed(self):
        for i, p in enumerate(TARGET, 1):
            self.rig.rows[i].update(goal=p, position=p, speed=150)
        scans = []
        def lose_permit(s):
            scans.append(s.now)
            if len(scans) == 7:
                s.ok = False
        self.rig.measure = lose_permit
        with self.assertRaises(RuntimeError):
            self.rig.run()

    def test_keeps_three_axes_unchanged_and_streams_while_moving(self):
        rig = self.rig
        rows = rig.run()
        self.assertEqual([rows[i]['goal'] for i in range(1, 6)], [484, 356, 499, 465, 532])
        self.assertEqual([w[:3] for w in rig.writes if w[1] != 42], [(2, 46, 150)])
        moves = rig.commands()
        self.assertTrue(any(w[5] for w in moves), 'should not require a full stop at every update')
        self.assertEqual([w[0] for w in moves], sorted([w[0] for w in moves], reverse=True))
        self.assertTrue(any(e['action'] == 'settled' and e['axis'] == 3 for e in rig.log))
        for i, _, g, p, old, _, _ in moves:
            self.assertIn(i, (2, 3))
            self.assertLessEqual(abs(g - old), 8)
            self.assertLessEqual(abs(g - p), 8)
            self.assertTrue(old < g <= 499 if i == 3 else 356 <= g < old)

    def test_simulated_transient_freezes_target_then_recovers(self):
        rig = self.rig
        first = []

        def transient(s):
            if not s.commands():
                return
            if not first:
                first.append(s.now)
                s.rows[3].update(position=413, moving=0, drive=1144)
            elif s.now - first[0] < .08:
                self.assertEqual(len(s.commands()), 1)
        rig.measure = transient
        rig.run()
        self.assertEqual(rig.rows[2]['goal'], 356)
        self.assertGreaterEqual(rig.commands()[1][-1] - first[0], .08)

    def test_repeat_high_output_and_lack_of_progress_stop(self):
        for raw, reason in ((1144, 'resistance'), (1129, 'progress'), (0, 'progress'),
                            (160, 'load'), (1024 + 165, 'load')):
            rig = Rig()

            def blocked(s):
                if s.commands():
                    s.rows[3].update(position=413, moving=0, drive=raw)
            rig.measure = blocked
            with self.assertRaisesRegex(RuntimeError, reason):
                rig.run()
            self.assertEqual(len(rig.commands()), 2)
            self.assertEqual(rig.commands()[-1][:3], (3, 42, 413))
            self.assertLess(rig.commands()[-1][-1] - rig.commands()[0][-1], .8)
            self.assertFalse(any(w[0] == 2 for w in rig.writes))

    def test_one_controller_for_different_starts(self):
        # The same geometry applies to a carry pose, a partial approach and
        # another lowered shelf slot. Never pan or extend below clearance.
        for start, order in (((512,568,503,466,642), [1,3,2]),
                             ((484,440,499,464,544), [2]),
                             ((604,356,499,465,760), [2,1,2]),
                             ((484,565,455,466,542), [3,2]),
                             ((484,568,499,465,532), [2])):
            rig = Rig()
            for i, p in enumerate(start, 1):
                rig.rows[i].update(position=p, goal=p, drive=0, speed=0)
            rows = rig.run()
            self.assertEqual(tuple(rows[i]['goal'] for i in range(1, 6)), TARGET+start[3:])
            self.assertEqual([e['axis'] for e in rig.log if e['action']=='settled'], order)
            self.assertFalse(any(w[0] in (4,5) for w in rig.writes))
            if order[0] == 2 and len(order)>1:
                self.assertEqual(next(e['goal'] for e in rig.log if e['action']=='settled'), 568)

    def test_never_moves_outside_profile(self):
        for axis, change in ((1, dict(goal=888, position=888)), (4, dict(goal=456, position=456)),
                             (5, dict(goal=900, position=900)), (3, dict(position=390, goal=390)),
                             (2, dict(fault=1)), (5, dict(voltage=55)),
                             (1, dict(torque=0)), (3, dict(temperature=80)), (2, dict(pending=1)),
                             (2, dict(drive=110)), (3, dict(moving=1))):
            rig = Rig()
            rig.rows[axis].update(change)
            with self.assertRaises(RuntimeError):
                rig.run()
            self.assertEqual(rig.writes, [])
        with self.assertRaises((ValueError, RuntimeError)):
            self.rig.run((484, 356, 510))
        self.assertFalse(self.rig.writes)

    def test_changed_ownership_or_goal_no_extra_writes(self):
        for mode in ('lost', 'foreign', 'cancelled', 'fault', 'reverse', 'late', 'fixed'):
            rig = Rig()

            def changed(s):
                if s.commands():
                    if mode == 'lost': s.owner = False
                    if mode == 'foreign': s.rows[3]['goal'] = 420 + 10
                    if mode == 'cancelled': s.ok = False
                    if mode == 'fault': s.rows[3]['fault'] = 1
                    if mode == 'reverse': s.rows[3]['position'] = 408
                    if mode == 'late': s.sleep(.6)
                    if mode == 'fixed': s.rows[4]['goal'] = 469
            rig.measure = changed
            with self.assertRaises(Exception):
                rig.run()
            self.assertFalse(any(w[0] != 3 for w in rig.writes))
            if mode in ('lost', 'foreign', 'fault'):
                self.assertEqual(len(rig.writes), 1, mode)
            else:
                self.assertLessEqual(len(rig.writes), 2, mode)
                if len(rig.writes) == 2:
                    self.assertEqual(rig.writes[-1][2], rig.writes[-1][3])

    def test_no_resend_after_uncertain_speed_write(self):
        rig = self.rig

        def broken(s):
            if s.writes[-1][1] == 46:
                raise OSError('lost acknowledgement')
        rig.after_write = broken
        with self.assertRaises(OSError):
            rig.run()
        self.assertEqual([w[:3] for w in rig.writes if w[0] == 2], [(2, 46, 150)])

    def test_noop_already_at_pose(self):
        for i, p in enumerate(TARGET, 1):
            self.rig.rows[i].update(goal=p, position=p, speed=150)
        self.rig.run()
        self.assertFalse(self.rig.writes)


if __name__ == '__main__':
    unittest.main()
