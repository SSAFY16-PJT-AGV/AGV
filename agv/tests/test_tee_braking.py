"""Regression coverage for motion of a returning shelf stripe. No I/O."""
import unittest
from unittest.mock import patch

from agv.tests.test_tee_return import ready, lock, scene


class IncomingStripeTests(unittest.TestCase):
    def test_distinguish_tracking_failure_from_elapsed_limit_and_offset(self):
        for expired in (True, False):
            r = ready()
            lock(r)
            r.step(scene(57), .05)
            self.assertTrue(r._piv.get("tracking"))
            if expired:
                r._piv["t"] = 11.99
            with patch.object(r.log, "log", wraps=r.log.log) as log:
                self.assertEqual(r.step(scene(96, dx=4, width=44), .05), (0., 0.))
            evidence, = [kw for _, kw in log.call_args_list
                         if kw.get("msg") == "dock_unconfirmed"]
            self.assertEqual(evidence["detail"],
                             "pivot_timeout" if expired else "turn_track_interrupted")
            self.assertAlmostEqual(evidence["offset_px"], -64., delta=1.)
            self.assertAlmostEqual(evidence["skew_px"], 4., delta=1.)
            self.assertFalse(evidence["aligned"])
            self.assertEqual(r.hold_reason, "line_lost")
            self.assertFalse(r.resume())

    def test_partial_shadow_can_slow_but_cannot_latch_brake_on_outside_tape(self):
        for side in ("left", "right"):
            r = ready(side)
            r._piv["t"] = 6.
            # The initial axle correction is finished before the line returns.
            r._piv["axle"].arc = 0.
            for x in (11, 12, 13):
                im = scene(x, width=32)
                im[188:, 109:130] = 20
                if side == "right":
                    im = im[:, ::-1].copy()
                self.assertAlmostEqual(abs(r.step(im, .05)[0]), .15)
            for x in (16, 20):
                cmd = r.step(scene(x if side == "left" else 320-x), .05)
            self.assertEqual(r.state, "pivot")
            self.assertAlmostEqual(abs(cmd[0]), .22)
            self.assertFalse(r._piv.get("braking"))
            cmd = r.step(scene(112 if side == "left" else 208), .05)
            self.assertTrue(r._piv["braking"])
            self.assertAlmostEqual(abs(cmd[0]), .15)

    def test_small_isolated_edge_on_trailing_rows_after_lock(self):
        for side in ("left", "right"):
            for defect in ("corner", "other", "wide", "interior", "control"):
                r = ready(side)
                lock(r, side)
                for x in range(57, 91, 4):
                    r.step(scene(x if side == "left" else 320-x, width=46), .05)
                self.assertEqual(r.state, "pivot")
                img = scene(91, width=46)
                if defect == "corner":
                    img[213:, :10] = 20
                elif defect == "wide":
                    img[213:, :35] = 20
                elif defect == "interior":
                    img[213:, 14:29] = 20
                elif defect == "other":
                    img[213:, -10:] = 20
                elif defect == "control":
                    img[191:, :10] = 20
                if side == "right":
                    img = img[:, ::-1].copy()
                cmd = r.step(img, .05)
                if defect == "corner":
                    self.assertEqual(r.state, "pivot", side)
                    self.assertGreater(abs(cmd[0]), 0)
                    for _ in range(8):
                        r.step(img, .05)
                self.assertEqual(r.state, "hold", (side, defect))

    def test_unknown_or_lost_tape_cannot_cancel_a_slowdown(self):
        for followup in (scene(start=240), scene(202), scene(122, extra=16)):
            r = ready()
            r._piv["t"] = 6.
            im = scene(12)
            im[188:, 109:130] = 20
            r.step(im, .05)
            cmd = r.step(followup, .05)
            self.assertLessEqual(max(map(abs, cmd)), .15)
            self.assertIn(r.state, ("pivot", "hold"))
            self.assertIsNone(r._dock)

