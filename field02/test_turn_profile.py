"""Synthetic frames and clock only. No motor adapter, camera, network or storage."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from agv import robotcfg, turn_profile
from agv.runner import ExploreRunner


ZERO = (0., 0.)
LEFT = (-.22, .22)
PROFILE = dict(robot='physical-2', side='left', verified=True, command=.22,
               duration_s=1., trial_id='ab'*16)


def stripe(i, x):
    # Change the unobstructed floor slightly between independent exposures.
    frame = np.full((240, 320, 3), 210+15*(i % 2), np.uint8)
    frame[10, 10] = (i, 100, 100)
    if x is not None:
        frame[:, x-9:x+10] = 24
    return frame


class TurnTests(unittest.TestCase):
    def setUp(self):
        clock = SimpleNamespace(monotonic=lambda: self.now)
        timer = patch.object(turn_profile, 'time', clock)
        timer.start()
        self.addCleanup(timer.stop)

    def begin(self, profile=PROFILE, side='left', robot='physical-2', timeout=8.):
        self.now, self.index = 100., 0
        self.events = []
        cfg = robotcfg.resolve(robot=robot).cfg
        cfg['recover']['pivot_timeout_s'] = timeout
        if profile is not None:
            cfg['turn_profiles'] = {side: deepcopy(profile)}
        self.original = deepcopy(cfg)
        log = SimpleNamespace(clock=lambda: self.now, log=self.log)
        self.r = ExploreRunner(cfg, log, robot_id=robot)
        self.r.ex.uturned = Mock()
        self.r._start_uturn(side)
        return self.r

    def log(self, kind, odo, **fields):
        row = dict(fields, type=kind, seq=len(self.events))
        self.events.append(row)
        return row

    def step(self, x, dt=.1):
        self.index += 1
        self.now += dt
        self.image = stripe(self.index, x)
        return self.r.step(self.image, dt)

    def report(self):
        row, = [e for e in self.events if e.get('msg') == 'uturn_commands']
        self.assertEqual(row['source'], 'runner_output')
        self.assertEqual(self.original, self.r.cfg)
        return row

    def assert_fault(self, reason):
        self.assertEqual((self.r.finished, self.r.finish_reason), (True, reason))
        self.assertEqual(self.step(160), ZERO)
        self.assertFalse(self.r.resume())
        self.r.ex.uturned.assert_not_called()
        report = self.report()
        self.assertFalse(report['success'])
        self.assertEqual(report['reason'], reason)

    def approach(self, side='left'):
        pair = LEFT if side == 'left' else LEFT[::-1]
        entering = 90 if side == 'left' else 230
        for x in (160, 320-entering, None, None, None, None, None, None, entering):
            self.assertEqual(self.step(x), pair)
        self.assertTrue(self.r._piv['empty'])

    def test_left_and_right_stop_on_center_then_confirm_without_more_rotation(self):
        for side in ('left', 'right'):
            with self.subTest(side=side):
                r = self.begin(dict(PROFILE, side=side), side=side)
                r.stall.update = Mock(return_value=1.7)
                self.approach(side)
                self.assertEqual(self.step(160), ZERO)
                self.assertEqual(r.state, 'pivot')
                r.ex.uturned.assert_not_called()
                self.assertEqual(self.step(161), ZERO)
                self.assertEqual((r.state, r.finished), ('follow', False))
                r.ex.uturned.assert_called_once()
                row = self.report()
                self.assertEqual((row['side'], row['profile_trial_id']), (side, PROFILE['trial_id']))
                self.assertTrue(row['success'])
                self.assertFalse(row['boosted'])
                self.assertEqual(row['command_count'], 9)
                self.assertAlmostEqual(row['duration_s'], .9)
                self.assertEqual(row['segments'][0]['command'], list(LEFT if side=='left' else LEFT[::-1]))

    def test_no_approved_profile_retains_legacy_behavior_and_logs_boost_after_clamp(self):
        for profile in (None, dict(PROFILE, verified=False)):
            r = self.begin(profile)
            r.stall.update = Mock(side_effect=[1., 1.37, 9., 1., 1., 1.])
            self.assertEqual(self.step(160), LEFT)
            self.assertEqual(self.step(None), tuple(v*1.37 for v in LEFT))
            self.assertEqual(self.step(None), (-.95, .95))
            self.assertEqual(self.step(None), LEFT)
            self.assertEqual(self.step(160), LEFT)
            self.assertEqual(self.step(160), ZERO)
            self.assertEqual(r.state, 'follow')
            row = self.report()
            self.assertTrue(row['boosted'])
            self.assertIsNone(row['profile_trial_id'])
            self.assertEqual([s['count'] for s in row['segments']], [1, 1, 1, 2])
            self.assertEqual(row['segments'][1]['command'], [v*1.37 for v in LEFT])
            self.assertEqual(row['segments'][2]['command'], [-.95, .95])
            self.assertAlmostEqual(sum(s['duration_s'] for s in row['segments']), .5)
            self.assertAlmostEqual(row['duration_s'], .5)

    def test_other_robot_and_other_direction_do_not_consume_template(self):
        self.begin(robot='physical-1')
        self.assertIsNone(self.r._turn_trace)
        self.assertEqual(self.step(None), LEFT)
        r = self.begin(None, side='right')
        r.stop()
        r.cfg['turn_profiles'] = {'left': PROFILE}
        self.assertIsNone(turn_profile.verified_profile(r.cfg, 'right', r.rc))

    def test_corrupted_approval_and_shorter_hard_limit_never_start(self):
        for change in (dict(robot='physical-1'), dict(side='right'), dict(command=.23),
                       dict(duration_s=True), dict(duration_s=float('nan')), dict(duration_s=8.1),
                       dict(duration_s=.3), dict(trial_id='abc'), dict(remainder=True)):
            with self.subTest(change=change):
                self.begin(dict(PROFILE, **change))
                self.assert_fault('uturn_profile_invalid')
                self.assertEqual(self.report()['command_count'], 0)
        self.begin(timeout=.8)
        self.assert_fault('uturn_profile_invalid')

    def test_premature_reappearance_overshoot_or_lost_center_never_rejoin(self):
        self.begin()
        for x in (160, 220, None, None, None, 90):
            self.assertEqual(self.step(x), LEFT)
        self.assertEqual(self.step(160), ZERO)
        self.assert_fault('uturn_profile_premature')
        self.begin()
        self.approach()
        self.assertEqual(self.step(210), ZERO)
        self.assert_fault('uturn_profile_overshoot')
        self.begin()
        self.approach()
        self.assertEqual(self.step(160), ZERO)
        self.assertEqual(self.step(None), ZERO)
        self.assert_fault('uturn_profile_lost_center')

    def test_start_gap_direction_and_fresh_camera_evidence_are_required(self):
        self.begin()
        self.assertEqual(self.step(None), ZERO)
        self.assert_fault('uturn_profile_start_unaligned')
        self.begin()
        self.assertEqual(self.step(160), LEFT)
        self.assertEqual(self.step(210), LEFT)
        self.assertEqual(self.step(160), ZERO)
        self.assert_fault('uturn_profile_no_clear_gap')
        self.begin()
        for x in (160, 210, None, None, None, None, None, None, None):
            self.assertEqual(self.step(x), LEFT)
        self.assertEqual(self.step(160), ZERO)
        self.assert_fault('uturn_profile_ambiguous')
        self.begin()
        self.assertEqual(self.step(160), LEFT)
        self.assertEqual(self.r._step_pivot(self.r.last_an, .05), ZERO)
        self.assert_fault('uturn_profile_camera')

    def test_time_alone_cannot_command_rejoin_even_if_a_center_line_never_leaves(self):
        for x in (160, None):
            self.begin()
            self.assertEqual(self.step(160), LEFT)
            for _ in range(10):
                cmd = self.step(x)
            self.assertEqual(cmd, ZERO)
            self.assert_fault('uturn_profile_timeout')
            self.assertLessEqual(self.report()['duration_s'], PROFILE['duration_s']+1e-9)

    def test_stop_cancellation_and_disconnect_before_first_output_are_distinct(self):
        r = self.begin(None)
        self.assertEqual(self.step(160), LEFT)
        self.now += .03742
        r.stop('user_stop')
        self.assert_fault('user_stop')
        self.assertAlmostEqual(self.report()['duration_s'], .03742)
        r = self.begin()
        r.arm_unstarted_disconnect_guard(Mock(side_effect=(False, True)))
        self.assertEqual(self.step(160), ZERO)
        self.assertEqual((r.state, r.hold_reason), ('hold', 'link_lost'))
        self.assertEqual((self.report()['duration_s'], self.report()['command_count']), (0., 0))

    def test_camera_gap_repeated_image_or_stall_precludes_boost_and_rejoin(self):
        for fault in ('repeat', 'gap', 'stall', 'invalid'):
            with self.subTest(fault=fault):
                r = self.begin()
                self.assertEqual(self.step(160), LEFT)
                if fault == 'stall':
                    r.stall.stalled = True
                    r.stall.update = Mock(return_value=1.5)
                if fault in ('invalid', 'repeat'):
                    pair = r.step(None if fault == 'invalid' else self.image.copy(), .05)
                else:
                    pair = self.step(245, .15 if fault == 'gap' else .05)
                self.assertEqual(pair, ZERO)
                self.assert_fault('uturn_profile_stall' if fault == 'stall' else 'uturn_profile_camera')


if __name__ == '__main__':
    unittest.main()
