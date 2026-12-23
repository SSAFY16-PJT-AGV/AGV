"""Synthetic westbound images, real navigation and a memory-only link."""
import hashlib
import time
import unittest
import uuid
from unittest.mock import Mock, patch

import cv2
import numpy as np

from agv import robotcfg
from agv.link import FakeLink, LinkController
from agv.nav import NavMap, Navigator
from agv.nav.navigator import ConfirmedStart, ConfirmedWestStart
from field02.align03 import next_blue
from field02.east_drive import east_cfg
from field02.test_n06_plan import MemoryLog
from field02.west_runner import WestRunner, _west_blue
from server.charge_trip import RAW, plan_trip


def picture(index, red=155, blue=85, missing=False):
    f = np.full((240, 320, 3), 225, np.uint8)
    if blue:
        # Match the #23 centre's ~.188 blue ROI, below the next-patch gate.
        width = 70 if blue > 125 else 45
        f[blue-int(blue*.39):blue+2, 160-width:160+width] = (190, 70, 20)
        if missing:
            f[:blue+2, 160:] = 225
    if red is not None:
        f[red:, 65:255] = (30, 40, 185)
    f[:, 149:171] = 25
    f[9, 9] = (index % 256, index // 256, 0)
    return f


class WestTests(unittest.TestCase):
    def setUp(self):
        self.cfg = robotcfg.resolve(robot='physical-2').cfg
        self.reference = cv2.imencode('.jpg', picture(0, None, 185))[1].tobytes()
        self.index = 0

    def origin(self, east=False):
        cls = ConfirmedStart if east else ConfirmedWestStart
        proof = cls('physical-2', 'N06', 'E7~r' if east else 'E6', uuid.uuid4().hex,
                    'a'*64, True, True, True, time.monotonic())
        return Navigator.from_confirmed_start(NavMap(RAW), proof)

    def start(self, reference=True):
        nav = self.origin()
        with patch('field02.west_runner.WEST_CENTER_SHA256', hashlib.sha256(self.reference).hexdigest()):
            self.r = WestRunner(self.cfg, MemoryLog(), nav, self.reference if reference else None)
        self.link = FakeLink('physical-2')
        self.link.hold_ready = True
        self.link.publish_observation = Mock(return_value=True)
        self.ctl = LinkController(self.link, nav, RAW, start_node='N06')
        self.ctl.attach(self.r)
        self.ctl.step(1.)
        self.link.send(plan_trip('0123456789abcdef', 'N06', 'E6', ['N03'])[1])
        self.ctl.step(1.1)
        self.assertEqual(self.r.state, 'follow')

    def tick(self, red=155, blue=85, missing=False, dt=.05):
        self.index += 1
        out = self.r.step(picture(self.index, red, blue, missing), dt)
        self.ctl.step(1.1+self.index*.05)
        return out

    def approach(self, reference=True):
        self.start(reference)
        r = self.r
        r.odo = 100.
        self.assertEqual(r.ex.choose_split(378.), 'left')
        r._dispatch(r._ev('split', (0., r.odo), 278., choice='left'))
        r.odo = 480.
        r._dispatch(r._ev('merge', (0., r.odo), 278.))
        for _ in range(12):
            self.tick()
        self.assertFalse(r._exit_fault, r.west_reason)

    def exit_red(self, reference=True):
        self.approach(reference)
        for i, y in enumerate(range(158, 239, 3)):
            self.tick(y, 85+i)
            if self.r._exit_fault:
                break
        for _ in range(6):
            self.tick(None, 112)
        self.assertTrue(self.r.red_exit, self.r.west_reason)
        self.assertFalse(self.link.events)

    def brake(self):
        self.exit_red()
        for y in range(114, 185, 2):
            self.tick(None, y)
        self.assertEqual(self.tick(None, 185), (0., 0.))
        self.assertFalse(self.r._exit_fault, self.r.west_reason)
        self.assertFalse(self.link.events)

    def assert_failed(self):
        self.assertFalse(self.r.center_verified)
        self.assertEqual((self.r.state, self.r.hold_reason), ('hold', 'nav_off_route'))
        self.assertFalse(self.r.resume())
        self.assertFalse(self.r.ex.holds_for('N03'))
        self.assertEqual(self.tick(), (0., 0.))
        self.assertFalse(self.link.events)

    def test_west_only_and_pinned_reference(self):
        with self.assertRaises(ValueError):
            WestRunner(self.cfg, MemoryLog(), self.origin(True))
        with self.assertRaises(ValueError):
            WestRunner(self.cfg, MemoryLog(), self.origin(), self.reference)
        self.start()
        self.assertEqual(self.r.cfg, east_cfg(self.cfg))
        self.assertAlmostEqual(self.r.speed_mm_s, 40.31734, places=4)
        for y in (85, 140, 185):
            f = picture(1, None, y)
            self.assertEqual(_west_blue(f, self.cfg)[0], next_blue(f, self.cfg))

    def test_no_reference_never_acknowledges_red_exit(self):
        self.exit_red(False)
        self.assert_failed()

    def test_brake_precedes_stationary_visual_confirmation_and_rear_clear(self):
        self.brake()
        for _ in range(4):
            self.assertEqual(self.tick(None, 185), (0., 0.))
            self.assertFalse(self.link.events)
        self.assertEqual(self.tick(None, 185), (0., 0.))
        self.assertTrue(self.r.center_verified, self.r.west_reason)
        self.assertEqual((self.r.state, self.r.hold_reason), ('hold', 'nav_hold'))
        self.assertEqual(len(self.link.events), 1)
        self.assertEqual(self.link.events[0]['stopped_at'], 'N03')
        self.assertFalse(self.r.resume())

    def test_stationary_drift_blocks_ack(self):
        self.brake()
        self.tick(None, 192)
        self.assert_failed()

    def test_lost_reference_and_map_ceiling_stop_early(self):
        for mode in ('missing', 'distance', 'jump', 'no_progress', 'stale', 'timeout'):
            with self.subTest(mode=mode):
                self.exit_red()
                if mode == 'distance':
                    self.r.odo = self.r._stop_req['pos']
                if mode == 'timeout':
                    self.r._exit_advance['elapsed'] = 3.79
                for _ in range(22 if mode == 'no_progress' else 1):
                    self.tick(None, 155 if mode == 'jump' else 112, mode == 'missing',
                              .15 if mode == 'stale' else .05)
                self.assert_failed()

    def test_turn_relocalization_and_unseen_split_fail_closed(self):
        for mode in ('pivot', 'relocalize', 'wrong_branch', 'missing_split', 'repeated'):
            with self.subTest(mode=mode):
                self.start()
                if mode == 'pivot':
                    self.r.state = 'pivot'
                elif mode == 'relocalize':
                    self.r.ex.relocalized = 1
                elif mode == 'wrong_branch':
                    self.r.choice = 'right'
                elif mode == 'repeated':
                    self.tick(None)
                    self.index -= 1
                    self.tick(None)
                for _ in range(5):
                    self.tick()
                self.assert_failed()


if __name__ == '__main__':
    unittest.main()
