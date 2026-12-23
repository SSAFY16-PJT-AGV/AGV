"""The same bottom-exit stop point for the eight destination colours."""
import unittest
from pathlib import Path

import cv2
import numpy as np

from agv import robotcfg
from agv.nav import NavMap
from agv.patch_exit import PatchExit
from field02.test_patch_exit import frame
from agv.tests.test_visual_patch_stop import runner, ZERO


class AllPatches(unittest.TestCase):
    def test_colour_independent_exit(self):
        graph = NavMap.load(str(Path(__file__).resolve().parents[1]/'maps'/'mat_ssafy_v3.json'))
        cfg = robotcfg.resolve(robot='physical-2').cfg
        pc = cfg['patch']
        self.assertTrue(pc['stop_on_exit'])
        self.assertEqual(pc['exit_offset_mm'], 75)
        for i in range(1, 9):
            node = 'N%02d' % i
            with self.subTest(node=node):
                detector = PatchExit.for_node(cfg, graph, node)
                self.assertEqual(graph.by_color[detector.color], node)
                self.assertEqual(pc['length_mm_by_color'].get(detector.color, pc['length_mm']), 150)
                lo, hi = pc['colors'][detector.color][0]
                hsv = np.uint8([[[(lo+hi)//2, 220, 230]]])
                paint = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)[0,0]
                states = [detector.update(frame(j, top, width=160, color=paint))
                          for j,top in enumerate([165]*3 + [175,185,195,205,215,223,230,234] + [236]*5)]
                self.assertEqual(states, ['observe']*2 + ['tracking']*9 + ['hold']*4 + ['arrived'])
                # Exercise the pending destination stop rather than a camera-only observation.
                r = runner(hold=True, target=node, offset=pc['exit_offset_mm'], start=node)
                for j, top in enumerate([165]*5 + [175,185,195,205,215,223,230,234] + [236]*5):
                    out = r.step(frame(j, top, width=160, color=paint), .05)
                    if j >= 13:
                        self.assertEqual(out, ZERO)
                    self.assertEqual(r.state, 'follow', (j, r.hold_reason, r.log.log.call_args_list[-2:]))
                end = r.odo
                for j in range(18,32):
                    out = r.step(frame(j), .05)
                    if r.state == 'hold':
                        break
                    self.assertTrue(all(0 < v <= .4 for v in out))
                self.assertEqual((r.state, r.hold_reason, out), ('hold', 'nav_hold', ZERO))
                self.assertAlmostEqual(r.odo-end, 75., delta=1.)
        for other in ('J06','D03','N09',None):
            with self.assertRaises(ValueError):
                PatchExit.for_node(cfg, graph, other)
