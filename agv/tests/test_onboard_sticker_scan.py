import unittest
from unittest.mock import patch
import cv2
import numpy as np

from agv.task.onboard_sticker_scan import locate_stickered_cube, locate_clipped_cube_hint, locate_work_surface_cube


def add_cube(im, x):
    cv2.rectangle(im, (x+25, 220), (x+170, 346), (94, 94, 94), -1)
    cv2.rectangle(im, (x+48, 275), (x+137, 305), (70, 70, 70), -1)
    cv2.rectangle(im, (x+27, 277), (x+47, 296), (178, 178, 178), -1)
    cv2.rectangle(im, (x+138, 289), (x+166, 313), (178, 178, 178), -1)


class OnboardStickerScanTests(unittest.TestCase):
    def test_wide_pair_between_scan_windows_is_detected(self):
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(294,205),(499,359),(55,55,55),-1)
        cv2.rectangle(im,(299,288),(340,327),(220,220,220),-1)
        cv2.rectangle(im,(467,278),(495,310),(220,220,220),-1)
        result=locate_work_surface_cube(im)
        self.assertEqual(result['status'],'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0],400,delta=4)
        self.assertFalse(result['motion_authorized'])

    def test_near_perspective_large_sticker_pair_requires_dark_face(self):
        from agv.task.two_view_candidates import front_sticker_pair
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(400,220),(599,359),(55,55,55),-1)
        cv2.rectangle(im,(418,304),(458,344),(220,220,220),-1)
        cv2.rectangle(im,(562,290),(586,321),(220,220,220),-1)
        def detect(f):return front_sticker_pair(f,(375,160,220,200),max_face_brightness=105,adaptive_lighting=True)
        self.assertEqual(detect(im)['status'],'candidate')
        cv2.rectangle(im,(470,270),(545,350),(180,180,180),-1)
        self.assertEqual(detect(im)['status'],'unknown')

    def test_single_sticker_on_right_clipped_dark_face_is_search_hint(self):
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(480,235),(639,359),(55,55,55),-1)
        cv2.rectangle(im,(563,317),(594,352),(220,220,220),-1)
        hint=locate_clipped_cube_hint(im)
        self.assertEqual(hint['status'],'candidate')
        self.assertEqual(hint['direction'],1)
        self.assertFalse(hint['motion_authorized'])

    def test_single_sticker_does_not_hint_without_dark_face(self):
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(563,317),(594,352),(220,220,220),-1)
        self.assertEqual(locate_clipped_cube_hint(im)['status'],'unknown')

    def test_more_bottom_clipping_requires_dark_face_above_and_below(self):
        from agv.task.two_view_candidates import front_sticker_pair
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(165,220),(365,359),(65,65,65),-1)
        cv2.rectangle(im,(169,300),(200,326),(239,212,171),-1)
        cv2.rectangle(im,(327,311),(361,338),(239,212,171),-1)
        def detect(frame):
            return front_sticker_pair(frame,(150,160,220,200),max_face_brightness=105,adaptive_lighting=True)
        self.assertEqual(detect(im)['status'],'candidate')
        cv2.rectangle(im,(220,240),(300,280),(180,180,180),-1)
        self.assertEqual(detect(im)['status'],'unknown')

    def test_work_surface_excludes_upper_reflection_but_keeps_ambiguity_checks(self):
        im=np.zeros((360,640,3),dtype=np.uint8)
        upper={'status':'candidate','sticker_centers_px':[[151,191],[264,206]],'cube_face_center_px':[207.5,198.5]}
        lower={'status':'candidate','sticker_centers_px':[[123,308],[277,323]],'cube_face_center_px':[200,315.5]}
        def pair(frame,roi,**kw):
            if roi==(0,0,220,200):return upper
            if roi==(0,160,220,200):return lower
            return {'status':'unknown'}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair',side_effect=pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker',return_value={'status':'unknown'}):
            self.assertEqual(locate_stickered_cube(im)['status'],'unknown')
            self.assertEqual(locate_work_surface_cube(im)['cube_face_center_px'],[200,315.5])

    def test_work_surface_rejects_multiple_lower_candidates(self):
        im=np.zeros((360,640,3),dtype=np.uint8)
        def pair(frame,roi,**kw):
            if roi not in ((0,160,220,200),(300,160,220,200)):return {'status':'unknown'}
            x=50 if roi[0]==0 else 350
            return {'status':'candidate','sticker_centers_px':[[x,300],[x+100,300]],'cube_face_center_px':[x+50,300]}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair',side_effect=pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker',return_value={'status':'unknown'}):
            self.assertEqual(locate_work_surface_cube(im)['status'],'unknown')
    def test_clipped_left_cube_gives_search_hint_only(self):
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(0,230),(145,355),(60,60,60),-1)
        cv2.rectangle(im,(0,280),(9,306),(220,220,220),-1)
        cv2.rectangle(im,(110,298),(142,328),(220,220,220),-1)
        hint=locate_clipped_cube_hint(im)
        self.assertEqual(hint['status'],'candidate')
        self.assertEqual(hint['direction'],-1)
        self.assertFalse(hint['motion_authorized'])

    def test_clipped_hint_rejects_markers_without_dark_face(self):
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(0,280),(9,306),(220,220,220),-1)
        cv2.rectangle(im,(110,298),(142,328),(220,220,220),-1)
        self.assertEqual(locate_clipped_cube_hint(im)['status'],'unknown')

    def test_perspective_tilted_stickers_with_dark_face_are_detected(self):
        from agv.task.two_view_candidates import front_sticker_pair
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(16,220),(188,359),(60,60,60),-1)
        cv2.rectangle(im,(17,283),(45,313),(220,220,220),-1)
        cv2.rectangle(im,(152,302),(186,332),(220,220,220),-1)
        r=front_sticker_pair(im,(0,160,220,200),max_face_brightness=105,adaptive_lighting=True)
        self.assertEqual(r['status'],'candidate')

    def test_edge_hint_survives_more_of_marker_entering_view(self):
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(0,230),(155,355),(60,60,60),-1)
        cv2.rectangle(im,(0,280),(18,308),(220,220,220),-1)
        cv2.rectangle(im,(120,299),(153,329),(220,220,220),-1)
        hint=locate_clipped_cube_hint(im)
        self.assertEqual(hint['status'],'candidate')
        self.assertEqual(hint['direction'],-1)
    def test_finds_edge_cube_without_caller_selected_roi(self):
        im = np.full((360, 640, 3), 180, np.uint8); add_cube(im, 0)
        result = locate_stickered_cube(im)
        self.assertEqual(result['status'], 'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0], 95, delta=3)
        self.assertFalse(result['motion_authorized'])

    def test_multiple_cubes_are_ambiguous(self):
        im = np.full((360, 640, 3), 180, np.uint8); add_cube(im, 0); add_cube(im, 300)
        self.assertEqual(locate_stickered_cube(im)['status'], 'unknown')

    def test_finds_cube_between_original_scan_windows_under_blue_light(self):
        im = np.full((360, 640, 3), 180, np.uint8); add_cube(im, 55)
        cv2.rectangle(im, (82, 277), (102, 296), (220, 160, 100), -1)
        cv2.rectangle(im, (193, 289), (221, 313), (220, 160, 100), -1)
        result = locate_stickered_cube(im)
        self.assertEqual(result['status'], 'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0], 150, delta=3)

    def test_no_cube_does_not_produce_target(self):
        im = np.full((360, 640, 3), 180, np.uint8)
        self.assertEqual(locate_stickered_cube(im)['status'], 'unknown')

    def test_blue_sticker_attached_to_white_glare_can_be_separated(self):
        im = np.full((360, 640, 3), 180, np.uint8); add_cube(im, 100)
        cv2.rectangle(im, (127, 277), (147, 296), (239, 212, 171), -1)
        cv2.rectangle(im, (238, 289), (266, 313), (239, 212, 171), -1)
        cv2.rectangle(im, (95, 277), (126, 296), (255, 255, 255), -1)
        result = locate_stickered_cube(im)
        self.assertEqual(result['status'], 'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0], 195, delta=4)
        self.assertFalse(result['motion_authorized'])

    def test_blue_glare_without_dark_face_is_not_cube(self):
        im = np.full((360, 640, 3), 180, np.uint8)
        cv2.rectangle(im, (127, 277), (147, 296), (239, 212, 171), -1)
        cv2.rectangle(im, (238, 289), (266, 313), (239, 212, 171), -1)
        cv2.rectangle(im, (95, 277), (126, 296), (255, 255, 255), -1)
        self.assertEqual(locate_stickered_cube(im)['status'], 'unknown')

    def test_face_check_tolerates_three_pixels_past_bottom_of_frame(self):
        im = np.full((360, 640, 3), 180, np.uint8)
        cv2.rectangle(im, (180, 220), (345, 359), (65, 65, 65), -1)
        cv2.rectangle(im, (180, 291), (207, 318), (239, 212, 171), -1)
        cv2.rectangle(im, (310, 302), (344, 328), (239, 212, 171), -1)
        result = locate_stickered_cube(im)
        self.assertEqual(result['status'], 'candidate')
        self.assertFalse(result['motion_authorized'])

    def test_bottom_clipping_does_not_skip_dark_face_check(self):
        im = np.full((360, 640, 3), 180, np.uint8)
        cv2.rectangle(im, (180, 289), (207, 316), (239, 212, 171), -1)
        cv2.rectangle(im, (310, 300), (344, 326), (239, 212, 171), -1)
        self.assertEqual(locate_stickered_cube(im)['status'], 'unknown')

    def test_five_pixel_bottom_clipping_keeps_dark_face_validation(self):
        from agv.task.two_view_candidates import front_sticker_pair
        im = np.full((360, 640, 3), 180, np.uint8)
        cv2.rectangle(im, (200, 220), (390, 359), (65, 65, 65), -1)
        cv2.rectangle(im, (204, 293), (238, 314), (239, 212, 171), -1)
        cv2.rectangle(im, (345, 300), (378, 327), (239, 212, 171), -1)
        result = front_sticker_pair(im, (175,160,220,200), max_face_brightness=105,
                                    adaptive_lighting=True, blue_stickers=True)
        self.assertEqual(result['status'], 'candidate')

    def test_six_pixel_bottom_clipping_keeps_dark_face_validation(self):
        from agv.task.two_view_candidates import front_sticker_pair
        im = np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(200,220),(390,359),(65,65,65),-1)
        cv2.rectangle(im,(204,294),(238,315),(239,212,171),-1)
        cv2.rectangle(im,(345,301),(378,328),(239,212,171),-1)
        result=front_sticker_pair(im,(175,160,220,200),max_face_brightness=105,
                                  adaptive_lighting=True,blue_stickers=True)
        self.assertEqual(result['status'],'candidate')

    def test_lower_edge_fallback_checks_both_visible_and_upper_face(self):
        from agv.task.two_view_candidates import front_sticker_pair
        im=np.full((360,640,3),180,np.uint8)
        cv2.rectangle(im,(200,220),(390,359),(65,65,65),-1)
        cv2.rectangle(im,(204,296),(238,317),(239,212,171),-1)
        cv2.rectangle(im,(345,303),(378,330),(239,212,171),-1)
        kw=dict(max_face_brightness=105,adaptive_lighting=True,blue_stickers=True)
        self.assertEqual(front_sticker_pair(im,(175,160,220,200),**kw)['status'],'candidate')
        cv2.rectangle(im,(230,255),(340,290),(180,180,180),-1)
        self.assertEqual(front_sticker_pair(im,(175,160,220,200),**kw)['status'],'unknown')

    def test_intermediate_scan_window_finds_valid_candidate(self):
        image = np.zeros((360, 640, 3), dtype=np.uint8)
        candidate = {'status':'candidate', 'sticker_centers_px':[[221,304],[362,314]],
                     'cube_face_center_px':[291.5,309]}
        def pair(frame, roi, **kw):
            return candidate if roi == (175,160,220,200) else {'status':'unknown'}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair', side_effect=pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker', return_value={'status':'unknown'}):
            self.assertEqual(locate_stickered_cube(image)['status'], 'candidate')

    def test_gripper_reflection_is_not_selected_as_cube(self):
        image = np.zeros((360, 640, 3), dtype=np.uint8)
        actual = {'status': 'candidate', 'sticker_centers_px': [[210, 302], [350, 313]],
                  'cube_face_center_px': [280, 307.5]}
        reflection = {'status': 'candidate', 'sticker_centers_px': [[385, 144], [474, 149]],
                      'cube_face_center_px': [429.5, 146.5]}
        def fake_pair(frame, roi, **kw):
            if roi == (0, 0, 220, 200) and kw['adaptive_lighting'] and not kw['blue_stickers']:
                return reflection
            if roi == (0, 0, 220, 200) and kw['blue_stickers']:
                return actual
            return {'status': 'unknown'}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair', side_effect=fake_pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker', create=True, return_value={
                 'status': 'candidate', 'center_px': [398, 161]}):
            self.assertEqual(locate_stickered_cube(image)['cube_face_center_px'], [280, 307.5])

    def test_reflection_above_shifted_gripper_marker_is_excluded(self):
        image = np.zeros((360,640,3), dtype=np.uint8)
        actual = {'status':'candidate','sticker_centers_px':[[224,303],[361,314]],
                  'cube_face_center_px':[292.5,308.5]}
        glare = {'status':'candidate','sticker_centers_px':[[397,150],[483,149]],
                 'cube_face_center_px':[440,149.5]}
        def pair(frame, roi, **kw):
            if roi == (0,0,220,200): return glare
            if roi == (175,160,220,200): return actual
            return {'status':'unknown'}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair', side_effect=pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker', return_value={
                 'status':'candidate','center_px':[400,191]}):
            self.assertEqual(locate_stickered_cube(image)['cube_face_center_px'], [292.5,308.5])

    def test_gripper_exclusion_ignores_lower_yellow_glare(self):
        image = np.zeros((360, 640, 3), dtype=np.uint8)
        reflection = {'status': 'candidate', 'sticker_centers_px': [[385, 144], [474, 149]],
                      'cube_face_center_px': [429.5, 146.5]}
        def fake_pair(frame, roi, **kw):
            return reflection if roi == (0, 0, 220, 200) else {'status': 'unknown'}
        def fake_marker(frame, roi):
            return {'status': 'candidate', 'center_px': [398, 161]} if roi == (325, 70, 125, 150) else {'status': 'unknown'}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair', side_effect=fake_pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker', side_effect=fake_marker):
            self.assertEqual(locate_stickered_cube(image)['status'], 'unknown')

    def test_candidates_from_different_search_modes_are_ambiguous(self):
        image = np.zeros((360, 640, 3), dtype=np.uint8)
        def fake_pair(frame, roi, **kw):
            if roi != (0, 0, 220, 200): return {'status': 'unknown'}
            x = 100 if not kw['blue_stickers'] else 300
            return {'status': 'candidate', 'sticker_centers_px': [[x, 250], [x+80, 250]],
                    'cube_face_center_px': [x+40, 250]}
        with patch('agv.task.onboard_sticker_scan.front_sticker_pair', side_effect=fake_pair), \
             patch('agv.task.onboard_sticker_scan.yellow_marker', create=True, return_value={'status': 'unknown'}):
            self.assertEqual(locate_stickered_cube(image)['status'], 'unknown')
