"""Drawing coordinates and measured slot identifiers must describe the same rack."""
import math
from pathlib import Path
import unittest

from agv.nav import NavMap
from agv.slot_map import SlotMap
from agv.tests.test_slot_map import warehouse


MAP = str(Path(__file__).resolve().parents[2] / 'maps' / 'mat_ssafy_v3.json')


class ShelfGeometryTests(unittest.TestCase):
    def test_drawing_centers_and_fronts_share_the_pan_origin(self):
        slots = SlotMap(NavMap.load(MAP))
        for shelf in ('N01', 'N02', 'N03', 'N04', 'N05', 'N06'):
            arc = slots.arc(shelf)
            self.assertEqual(100, arc.height_mm)
            for k, (deg, x, y) in enumerate([(45, 127.279, 127.279), (15, 173.867, 46.587),
                                             (-15, 173.867, -46.587), (-45, 127.279, -127.279)], 1):
                face = arc.frame(k)
                self.assertEqual(deg, face.yaw_deg)
                self.assertAlmostEqual(145., math.hypot(face.x + 145., face.y))
                u, v = face.point(35.)
                self.assertAlmostEqual(x, u + 145., places=3)
                self.assertAlmostEqual(y, v, places=3)
                d, side = face.project(*face.point(32., -7.))
                self.assertAlmostEqual(d, 32.)
                self.assertAlmostEqual(side, -7.)
        binding = slots.binding('N02')
        self.assertEqual([5, 6, 7, 8], binding['slot_ids'])
        self.assertEqual('D02', binding['stop'])
        self.assertEqual(180, binding['arc']['target_radius_mm'])
        self.assertEqual([45, 15, -15, -45], binding['arc']['angles_deg'])

    def test_custom_maps_do_not_inherit_v3(self):
        slots = SlotMap(NavMap(warehouse()))
        self.assertIsNone(slots.arc('rack-west'))
        self.assertEqual([40, 91, 44, 57, 14], slots.binding('rack-west')['slot_ids'])
        self.assertIsNone(slots.binding('B')['arc'])

    def test_routing_can_use_custom_ids_but_teaching_requires_matching_geometry(self):
        m = NavMap.load(MAP)
        m.raw['shelf_ids'] = {'N02': [101, 102, 103, 104, 105]}
        slots = SlotMap(m)
        self.assertEqual('D02', slots.destination('N02', 5))
        with self.assertRaises(ValueError):
            slots.binding('N02')

    def test_arcs_are_per_shelf_and_support_asymmetric_spacing(self):
        from agv.shelf_geometry import load_arcs
        spec = dict(front_radius_mm=140, target_radius_mm=181, height_mm=112,
                    face_width_mm=40, angles_deg=[41, 9, -36])
        ids = {'left': [1, 2, 3], 'right': [4]}
        def load(**overrides):
            return load_arcs({'map_arcs': {'w@v2': [dict(spec, shelves=['left'], **overrides)]}},
                             'w@v2', ids)
        self.assertEqual({'left'}, set(load()))
        self.assertEqual(9., load()['left'].frame(2).yaw_deg)
        for invalid in (dict(angles_deg=[10, 0]), dict(angles_deg=[10, 10, -10]),
                        dict(angles_deg=[-5, 0, 1]), dict(angles_deg=[40, True, -45]),
                        dict(angles_deg=[50, float('nan'), 0]), dict(angles_deg=[90, 20, -5]),
                        dict(front_radius_mm=-1), dict(target_radius_mm=140), dict(height_mm=0),
                        dict(face_width_mm=float('inf')), dict(extra=True)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load(**invalid)
        for key in (0, 4, 1.0, True):
            with self.assertRaises(ValueError):
                load()['left'].frame(key)
