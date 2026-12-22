"""Patch visits, line evidence and holding a network order are distinct."""
import unittest
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from agv.linecam import DEFAULT_CONFIG, PatchTracker, analyze
from agv.link.observations import RouteObservations
from agv.runner import ExploreRunner
from agv.link.controller import LinkController
from agv.nav import Navigator, NavMap


def patch(hue, saturation):
    hsv = np.full((240, 320, 3), (hue, saturation, 132), dtype=np.uint8)
    hsv[:, 143:177] = (0, 0, 70)
    return analyze(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), DEFAULT_CONFIG)


class PatchVisit(unittest.TestCase):
    def test_gap_reports_the_camera_anchor_without_a_projected_position(self):
        raw = json.loads((Path(__file__).resolve().parents[2] / 'maps/mat_ssafy_v3.json').read_bytes())
        nav = Navigator(NavMap(raw), start='N04')
        nav.set_route(['N04','N05'])
        nav.on_patch('purple', 10.)
        c = LinkController(SimpleNamespace(publish_observation=lambda msg: None), nav, raw)
        c.runner = SimpleNamespace(odo=10000., state='follow', lost_s=.1, finished=False,
                                   route_observations=RouteObservations())
        for lost in (False, True):
            if lost:
                nav.on_gap()
                c.runner.state, c.runner.hold_reason, c.error = 'hold', 'line_lost', 'line_lost'
            s = c.state()
            self.assertEqual((s['last_node'],s['next_node'],s['dir']), ('N04','N05','fwd'))
            self.assertIsNone(s['pose'])
            self.assertIsNone(s['progress'])
            self.assertEqual(s['status'], 'ERROR' if lost else 'MOVING')

    def test_one_visit_across_loss_of_saturation_without_weak_entries(self):
        for hue, name in [(136, 'purple'), (66, 'green'), (10, 'orange')]:
            strong, muted = patch(hue, 135), patch(hue, 68)
            self.assertLess(muted.patch_fracs[name], DEFAULT_CONFIG['patch']['off_frac'])
            tracker = PatchTracker(DEFAULT_CONFIG)
            data = [muted]*8 + [strong]*3 + [muted]*7 + [strong]*4
            events = [(i, tracker.update(a)) for i, a in enumerate(data)]
            self.assertEqual([(i, c) for i, c in events if c], [(10, name)])

    def test_real_clear_then_return_and_new_patch_are_observable(self):
        a, b, blank = patch(53, 120), patch(110, 120), patch(53, 0)
        tracker = PatchTracker(DEFAULT_CONFIG)
        data = [a]*3 + [blank]*5 + [a]*3 + [b]*3
        self.assertEqual(list(filter(None, map(tracker.update, data))), ['green', 'green', 'blue'])

    def test_new_patch_does_not_inherit_a_weak_entry_vote(self):
        tracker = PatchTracker(DEFAULT_CONFIG)
        a, b = patch(53, 120), patch(110, 120)
        for obs in [a]*3 + [b]*2 + [patch(110, 50)]*4:
            tracker.update(obs)
        self.assertEqual([tracker.update(b) for _ in range(3)], [None, None, 'blue'])

    def test_line_loss_while_serving_is_a_zero_output_hold_without_a_completion(self):
        r = ExploreRunner(DEFAULT_CONFIG, SimpleNamespace(log=lambda *a, **k: None))
        r.route_observations = RouteObservations()
        r.last_cmd = (.3, .3)
        blank = np.full((240, 320, 3), 200, np.uint8)
        for _ in range(25):
            last = r.step(blank, .05)
        self.assertEqual(last, (0., 0.))
        self.assertFalse(r.finished)
        self.assertEqual((r.state, r.hold_reason), ('hold', 'line_lost'))
        self.assertEqual(r.step(np.zeros_like(blank), .05), (0., 0.))
        self.assertEqual(r.route_observations.drain(), [])

    def test_line_loss_is_a_latched_error_with_no_rear_clear(self):
        c = LinkController.__new__(LinkController)
        c.book = SimpleNamespace(current={'order_id':'a','seq':1,'released_until':'goal'})
        c.runner = SimpleNamespace(state='hold', hold_reason='line_lost', finished=False)
        c._route_hold = False
        c._stopped = set()
        c._reconcile = c.error = None
        c.nav = SimpleNamespace()
        c._note = lambda *a, **k: None
        c._watch_stop()
        self.assertEqual(c.error, 'line_lost')
        self.assertEqual(c.status(), 'ERROR')
        self.assertFalse(c._stopped)
