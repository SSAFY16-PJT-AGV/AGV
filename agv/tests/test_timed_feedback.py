"""Offline timing and fault replay only. No hardware or motion entry point."""
import unittest

from agv.task.arm_trajectory import _Monitor
from agv.task.pose_timing import plan, predict
from agv.tests.test_arm_trajectory import Rig
from agv.tests.test_paired_hold import PairBus
from agv.tools.n02_pose import TAUGHT


class TimedFeedbackTest(unittest.TestCase):
    def setUp(self):
        rows = Rig().rows
        for axis, (p, raw) in enumerate(zip((486, 560, 409, 465, 531),
                                             (45, 1084, 1069, 0, 0)), 1):
            rows[axis].update(position=p, drive=raw)
        self.profile = plan(rows, TAUGHT, 5)
        self.assertEqual([r['speed'] for r in self.profile], [None, 41, 18, None, None])

    def replay(self, latency, stalled=False):
        bus = PairBus()
        bus.latency = latency
        monitors = {}
        for i, row in bus.rows.items():
            p = self.profile[i-1]
            row.update(speed=p['speed'], goal=p['goal'], position=p['position'])
            monitors[i] = _Monitor(p['position'], p['goal'], 0.)

        def sample(rig):
            if rig.writes:
                return  # PairBus models immediate response to a hold.
            positions = predict(self.profile, rig.now)
            for i, row in rig.rows.items():
                if stalled and i == 3:
                    row.update(position=409, moving=0, drive=1024 + 120)
                    continue
                p = positions[i-1]
                row.update(position=round(p), moving=int(p != row['goal']), drive=30)

        bus.on_read = sample
        return bus, monitors

    def test_independent_arrival_does_not_interrupt_other_axis(self):
        bus, monitors = self.replay(.01)
        arrivals, settled = {}, set()
        for _ in range(530):
            for i, row in bus.read_pair().items():
                if not row['moving']:
                    arrivals.setdefault(i, bus.now)
                if monitors[i].update(row, bus.now) == 'settled':
                    settled.add(i)
        self.assertEqual(settled, {2, 3})
        self.assertLess(arrivals[2], arrivals[3])
        for i in (2, 3):
            self.assertAlmostEqual(arrivals[i], self.profile[i-1]['eta'], delta=.011)
        self.assertEqual(bus.writes, [])

    def test_persistent_elbow_output_requests_one_paired_hold(self):
        # Hypothetical delays from the earlier scan range. This does not bound
        # actual reaction time or prove a physical stop.
        for latency in (.209, .262):
            with self.subTest(latency=latency):
                bus, monitors = self.replay(latency, stalled=True)
                for i, row in bus.read_pair().items():
                    self.assertEqual(monitors[i].update(row, bus.now), 'wait')
                before = bus.read_pair()
                self.assertEqual(monitors[2].update(before[2], bus.now), 'wait')
                with self.assertRaisesRegex(RuntimeError, 'sustained resistance'):
                    monitors[3].update(before[3], bus.now)
                result = bus.hold()
                shoulder = round(predict(self.profile, 3 * latency)[1])
                self.assertLess(shoulder, before[2]['position'])
                self.assertEqual(bus.writes, [{2: shoulder, 3: 409}])
                self.assertEqual(result['status'], 'held')
                self.assertFalse(result['physical_stop_verified'])
