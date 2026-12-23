"""Offline timing examples for the five physical-1 axes."""
import unittest
from unittest.mock import patch

from agv.task.pose_timing import plan, predict
from agv.task.arm_trajectory import assess_start
from agv.tools import n02_pose
from agv.tests.test_arm_trajectory import Rig


class PoseTimingTest(unittest.TestCase):
    def setUp(self):
        self.rows = Rig().rows
        self.rows[1].update(position=487, drive=60)
        self.rows[5].update(position=532)

    def test_five_measured_deltas_only_arm_speeds(self):
        result = plan(self.rows, n02_pose.TAUGHT, 5)
        self.assertEqual([r['delta'] for r in result], [-3, -208, 87, 1, 228])
        self.assertEqual([r['speed'] for r in result], [None, 42, 17, None, None])
        self.assertEqual([r['goal'] for r in result], [484, 356, 499, 465, 532])
        self.assertEqual(result[1]['rate'], -41.6)
        self.assertEqual(result[2]['rate'], 17.4)

    def test_arrival_is_independent_and_no_overshoot(self):
        p = plan(self.rows, n02_pose.TAUGHT, 5)
        self.assertEqual(predict(p, 0), (487, 564, 412, 465, 532))
        self.assertEqual(predict(p, 5), (487, 356, 497, 465, 532))
        self.assertEqual(predict(p, 6), (487, 356, 499, 465, 532))
        self.assertAlmostEqual(p[1]['eta'], 208 / 42)
        self.assertAlmostEqual(p[2]['eta'], 87 / 17)
        self.assertEqual(predict(p, 100), predict(p, 6))

    def measured(self):
        rig = Rig()
        for axis, (position, raw) in enumerate(zip((486, 560, 409, 465, 531),
                                                   (45, 1084, 1069, 0, 0)), 1):
            rig.rows[axis].update(position=position, drive=raw)
        return rig

    def test_physical1_readback_estimates_do_not_override_preflight(self):
        rig = self.measured()
        p = plan(rig.rows, n02_pose.TAUGHT, 5)
        self.assertEqual([r['delta'] for r in p], [-2, -204, 90, 1, 229])
        self.assertEqual([r['speed'] for r in p], [None, 41, 18, None, None])
        self.assertAlmostEqual(p[2]['eta'] - p[1]['eta'], 1 / 41)
        self.assertEqual(predict(p, 5), (486, 356, 499, 465, 531))
        summary = assess_start(self.samples(rig))
        self.assertEqual([summary[i]['mode'] for i in (2, 3)], ['holding_offset'] * 2)
        self.assertEqual([summary[i]['drive'] for i in (2, 3)], [60, 45])
        self.assertEqual([summary[i]['error'] for i in (2, 3)], [3, 2])
        with self.assertRaisesRegex(RuntimeError, 'holding offset.*sequential'):
            rig.run()
        self.assertEqual(rig.writes, [])

    def samples(self, rig):
        return [(t, {i: dict(row) for i, row in rig.rows.items()})
                for t in (0., .15, .30, .45)]

    def test_steady_output_alone_is_not_a_correction(self):
        for change in (dict(drive=60), dict(drive=1085), dict(drive=1144),
                       dict(position=561), dict(position=557), dict(speed_now=50),
                       dict(moving=1), dict(torque=0), dict(fault=1), dict(pending=1),
                       dict(voltage=55), dict(temperature=80), dict(drive=1084.0)):
            rig = self.measured()
            rig.rows[2].update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                assess_start(self.samples(rig))

    def test_changing_offset_or_stale_sample_invalidates_window(self):
        for change in (dict(goal=564), dict(speed=41), dict(position=561, drive=1069),
                       dict(drive=0), dict(moving=1)):
            samples = self.samples(self.measured())
            samples[0][1][2].update(change)
            with self.assertRaises(RuntimeError):
                assess_start(samples)
        samples = self.samples(self.measured())
        for bad in (samples[:3], list(reversed(samples)), samples[:3] + [(1., samples[3][1])],
                    [(0., r) for _, r in samples], [(float('nan'), samples[0][1])] + samples[1:]):
            with self.assertRaises(RuntimeError):
                assess_start(bad)

    def test_readonly_entry_and_recalculation(self):
        self.rows[2].update(goal=550, position=549)
        self.rows[3].update(goal=458, position=459)
        with patch.object(n02_pose, '_start_samples',
                          return_value=self.samples(self)) as read:
            p = n02_pose.preview(seconds=4)
        read.assert_called_once_with()
        self.assertEqual([r['speed'] for r in p], [None, 48, 10, None, None])

    def test_timed_preview_replays_eight_real_scans(self):
        rig = self.measured()
        for i, (temp, voltage) in enumerate(zip((21, 21, 21, 18, 19),
                                                (64, 64, 65, 64, 65)), 1):
            rig.rows[i].update(temperature=temp, voltage=voltage)
        times = (0., .137, .2912, .4495, .5895, .7263, .8766, 1.0189)
        samples = [(t, {i: dict(r) for i, r in rig.rows.items()}) for t in times]
        with patch.object(n02_pose, '_start_samples', return_value=samples):
            p = n02_pose.preview()
            self.assertEqual([r['speed'] for r in p], [None, 41, 18, None, None])
            self.assertEqual([r['start']['mode'] for r in p[1:3]], ['holding_offset']*2)
            samples[2][1][3]['drive'] = 1144
            with self.assertRaisesRegex(RuntimeError, 'unstable start axis 3'):
                n02_pose.preview()
        self.assertFalse(rig.writes)

    def test_exact_goal_and_unchanged_accessories_get_no_speed(self):
        for i, g in enumerate(n02_pose.TAUGHT[:3], 1):
            self.rows[i].update(position=g, goal=g)
        self.rows[5]['position'] = 531
        p = plan(self.rows, n02_pose.TAUGHT, 5)
        self.assertTrue(all(r['speed'] is None for r in p))
        self.assertEqual(predict(p, 3), (484, 356, 499, 465, 531))
        self.assertEqual(p[4]['goal'], 532)

    def test_invalid_record_or_time_and_excessive_speed(self):
        for sec in (0, -2, True, float('inf'), float('nan'), 0.2):
            with self.assertRaises(ValueError):
                plan(self.rows, n02_pose.TAUGHT, sec)
        for target in ((484, 356), (484, 356, 510, 466, 760), (484, 356., 499, 466, 760)):
            with self.assertRaises(ValueError):
                plan(self.rows, target, 5)
        with self.assertRaises(ValueError):
            predict(plan(self.rows, n02_pose.TAUGHT, 5), -1)

    def test_invalid_or_moving_sample(self):
        for change in (dict(position=True), dict(position=899), dict(moving=1),
                       dict(fault=1), dict(torque=0), dict(goal=420)):
            with self.assertRaises(ValueError):
                plan({**self.rows, 3: dict(self.rows[3], **change)}, n02_pose.TAUGHT, 5)
