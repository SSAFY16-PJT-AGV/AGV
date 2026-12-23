"""Servo only on a visible returning stripe. Synthetic camera, no hardware."""
import unittest

from agv.tests.test_docking import runner, scene
from agv.tests.test_tee_axle import approaching, stripe


def ready(side="left"):
    # Execute a calibrated approach to load the same state as a real order.
    r = approaching()
    r.rc["dock_track_s"] = 4.
    for i in range(80):
        r.step(stripe(18+4*i), .05)
        if r.state == "pivot":
            break
    assert r.state == "pivot"
    r._piv.update(t=7.4, side=side)
    for _ in range(3):
        r.step(scene(start=240), .05)
    return r


def lock(r, side='left'):
    for x in range(29, 56, 3):
        r.step(scene(x if side == 'left' else 320-x), .05)


class ReturnTrackTests(unittest.TestCase):
    def test_verified_return_can_settle_after_acquisition_deadline(self):
        for side in ('left', 'right'):
            r = ready(side)
            lock(r, side)
            for x in range(56, 161, 4):
                frame = scene(x if side == 'left' else 320-x)
                if r.step(frame, .05) == (0.,0.):
                    break
            for _ in range(6):
                if r.state != "pivot":
                    break
                r.step(frame, .05)
            self.assertEqual(r.state, "follow", side)
            self.assertIsNotNone(r._dock)
            self.assertAlmostEqual(r.decision['pos'], r.odo)

    def test_unseen_wrong_side_frozen_and_late_lines_still_time_out(self):
        for x0, dx in ((-80,0), (291,-2), (45,0), (66,-3), (-200,0)):
            r = ready()
            for i in range(12):
                x = x0+i*dx
                im = scene(x) if x>0 else scene(start=240)
                if i >= 9 and x0 == -200:
                    im = scene(160)
                cmd = r.step(im, .05)
            self.assertEqual((r.state,cmd), ("hold",(0.,0.)))
            self.assertFalse(r.resume())

    def test_no_new_line_search_after_verified_return(self):
        for img in (scene(start=240), scene(108), scene(43), scene(54,extra=235)):
            r = ready()
            lock(r)
            r.step(scene(57), .05)
            self.assertEqual(r.state,"pivot")
            self.assertEqual(r.step(img, .05), (0.,0.))
            self.assertEqual(r.state, "hold")

    def test_frozen_return_and_absolute_deadline(self):
        for frozen in (True,False):
            r = ready()
            lock(r)
            if not frozen:
                r._piv['t'] = 11.98
            for i in range(6):
                cmd = r.step(scene(57+int(not frozen)*i),.05)
            self.assertEqual((r.state,cmd), ("hold",(0.,0.)))

    def test_no_tracking_time_without_local_axle_calibration(self):
        r = runner(config={'recover': {'dock_track_s':4.}})
        r._piv.update(t=7.56)
        lock(r)
        r.step(scene(57), .05)
        self.assertEqual(r.state, 'hold')
