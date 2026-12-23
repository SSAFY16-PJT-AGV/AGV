"""In-memory regression checks for the N06 visual stop. No device I/O."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from field02 import approach
from field02.test_retry import RetryCamera, Trace, view


# Frame 32 is at 1.60 seconds and still has >2% yellow. At frame 33 the
# shrinking floor patch has reached the lower border with <2% remaining.
DESCENT = [150] * 4 + list(range(153, 235, 3))
FIRST_STOP = len(DESCENT) + 1


def descent(i):
    top = DESCENT[i-1] if i < FIRST_STOP else 236
    return view(i, top, None)


class TestVisualStop(unittest.TestCase):
    def setUp(self):
        self.cfg = approach.robotcfg.resolve(robot='physical-2').cfg
        self.camera = RetryCamera(descent)
        self.drive = Trace(self.camera)
        self.frames, self.details = [], {}
        threads = SimpleNamespace(Thread=Mock(), Lock=threading.Lock, Event=threading.Event)
        for change in (patch.object(approach, 'time', self.camera),
                       patch.object(approach, 'threading', threads)):
            change.start()
            self.addCleanup(change.stop)

    def once(self):
        return approach.run_once(self.camera, self.cfg, self.drive, self.frames,
                                 retry=True, details=self.details, visual=True)

    def assert_stopped(self, frame):
        after = [(i, l, r) for i, _, l, r in self.drive.trace if i >= frame]
        self.assertTrue(after)
        self.assertEqual(frame, after[0][0])
        self.assertFalse(any(l or r for _, l, r in after))
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_long_descent_then_five_stopped_views_with_residual_yellow(self):
        before = approach.analyze(descent(FIRST_STOP-1), self.cfg).patch_fracs['yellow']
        at_stop = approach.analyze(descent(FIRST_STOP), self.cfg).patch_fracs['yellow']
        self.assertGreater(before, .02)
        self.assertTrue(0. < at_stop <= .02)
        reason, nominal = self.once()
        self.assertEqual('yellow_exit', reason)
        self.assertEqual(FIRST_STOP + 4, self.camera.frames)
        self.assertTrue(0. < nominal <= 320.)
        self.assertTrue(self.details['yellow_motion'])
        self.assertTrue(self.details['extended'])
        self.assertEqual(.02, self.details['stop_threshold'])
        self.assertTrue(any(1.2 < t < 1.65 and l > 0 and r > 0
                            for _, t, l, r in self.drive.trace))
        self.assert_stopped(FIRST_STOP)

    def test_yellow_reappears_while_stopped(self):
        self.camera.source = lambda i: descent(i) if i <= FIRST_STOP + 1 else view(i, 210, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(FIRST_STOP)

    def test_no_progress_no_extension(self):
        self.camera.source = lambda i: view(i, 150, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertFalse(self.details['extended'])
        self.assertTrue(all(t < 1.2 for _, t, l, r in self.drive.trace if l or r))
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_old_motion_alone_does_not_extend_a_stalled_boundary(self):
        # New image data continue arriving, but the boundary stops at 0.5 s.
        self.camera.source = lambda i: view(i, DESCENT[min(i, 10)-1], None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertTrue(any(l or r for _, _, l, r in self.drive.trace))
        self.assertTrue(all(t < 1.2 for _, t, l, r in self.drive.trace if l or r))
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_tiny_remaining_area_away_from_bottom_is_not_arrival(self):
        def displaced(i):
            if i < FIRST_STOP:
                return descent(i)
            frame = view(i, None, None)
            frame[145:151, 50:130] = (35, 195, 235)
            return frame
        self.camera.source = displaced
        with self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(FIRST_STOP)

    def test_initial_tiny_patch_is_not_an_exit_or_permission_to_move(self):
        self.camera.source = lambda i: view(i, 236, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertFalse(any(any(pair) for pair in self.drive.calls))

    def test_delayed_confirmation_cannot_resume_or_report_success(self):
        self.camera.delay[FIRST_STOP + 2] = .2
        with self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(FIRST_STOP)

    def test_repeated_confirmation_frame_is_rejected(self):
        self.camera.source = lambda i: descent(min(i, FIRST_STOP))
        with self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(FIRST_STOP)

    def test_sudden_loss_during_approach(self):
        self.camera.source = lambda i: descent(i) if i < 15 else view(i, None, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(15)

    def test_missing_stripe_during_approach(self):
        def without_line(i):
            frame = descent(i)
            if i >= 11:
                frame[:, 151:170] = (222, 232, 240)
            return frame
        self.camera.source = without_line
        with self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(11)

    def test_stall_blocks_next_output(self):
        runner = approach.approach(self.cfg, retry=True)
        update = runner.stall.update
        def inject_stall(*args):
            speed = update(*args)
            if self.camera.frames >= 9:
                runner.stall.stalled = True
            return speed
        with patch.object(approach, 'approach', return_value=runner), \
                patch.object(runner.stall, 'update', side_effect=inject_stall), \
                self.assertRaises(RuntimeError):
            self.once()
        self.assert_stopped(9)

    def test_distance_budget_ends_an_unfinished_descent(self):
        self.camera.source = lambda i: view(i, 150 + max(0, i-4) * 3 // 2, None)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertGreaterEqual(self.details['nominal_mm'], 320)
        self.assertTrue(self.details['extended'])
        self.assertLess(self.camera.now, 2.45)
        self.assertEqual((0., 0.), self.drive.calls[-1])

    def test_absolute_deadline_despite_downward_progress(self):
        # The off-centre through stripe slows the nominal forward component.
        self.camera.source = lambda i: view(i, 150 + max(0, i-4) * 3 // 2)
        with self.assertRaises(RuntimeError):
            self.once()
        self.assertTrue(self.details['yellow_motion'])
        self.assertTrue(self.details['extended'])
        self.assertGreaterEqual(self.camera.now, 2.45)
        self.assertLess(self.details['nominal_mm'], 320)
        self.assertTrue(all(t < 2.45 for _, t, l, r in self.drive.trace if l or r))
        self.assertEqual((0., 0.), self.drive.calls[-1])


if __name__ == '__main__':
    unittest.main()
