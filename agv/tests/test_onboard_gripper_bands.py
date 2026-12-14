import unittest
import cv2
import numpy as np

from agv.task.onboard_gripper_bands import midpoint, yellow_marker, RAISED_MARKER_ROI, tilted_marker_pair


class GripperBandTests(unittest.TestCase):
    def tilted_frame(self):
        hsv = np.zeros((360, 640, 3), np.uint8)
        hsv[85:125, 185:235] = (2, 150, 150)
        hsv[88:108, 382:410] = (30, 100, 150)
        hsv[110:125, 410:428] = (30, 100, 150)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def test_tilted_pose_joins_two_yellow_fragments(self):
        result = tilted_marker_pair(self.tilted_frame(), (614,365,552,466,790))
        self.assertEqual(result['status'], 'candidate')
        self.assertTrue(390 < result['yellow_px'][0] < 415)
        self.assertFalse(result['motion_authorized'])

    def test_tilted_pose_rejects_different_pose(self):
        result = tilted_marker_pair(self.tilted_frame(), (614,365,552,466,818))
        self.assertEqual(result['status'], 'unknown')

    def test_tilted_pose_rejects_missing_yellow(self):
        frame = self.tilted_frame()
        frame[:, 360:] = 0
        self.assertEqual(tilted_marker_pair(frame, (614,365,552,466,790))['status'], 'unknown')

    def test_tilted_pose_accepts_dim_split_marker(self):
        hsv = cv2.cvtColor(self.tilted_frame(), cv2.COLOR_BGR2HSV)
        hsv[:, 360:] = 0
        hsv[90:100, 390:400] = (30, 100, 150)
        hsv[110:120, 410:420] = (30, 100, 150)
        result = tilted_marker_pair(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (614,365,552,466,790))
        self.assertEqual(result['status'], 'candidate')

    def test_tilted_pose_accepts_fragmented_marker_without_glare(self):
        hsv = cv2.cvtColor(self.tilted_frame(), cv2.COLOR_BGR2HSV)
        hsv[:, 360:] = 0
        for y, x in ((90, 385), (90, 405), (110, 385), (110, 405)):
            hsv[y:y+10, x:x+10] = (30, 100, 150)
        result = tilted_marker_pair(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (614,365,552,466,790))
        self.assertEqual(result['status'], 'candidate')
        self.assertFalse(result['motion_authorized'])

    def test_tilted_pose_rejects_oversaturated_region(self):
        hsv = cv2.cvtColor(self.tilted_frame(), cv2.COLOR_BGR2HSV)
        hsv[80:130, 378:432] = (30, 100, 150)
        result = tilted_marker_pair(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (614,365,552,466,790))
        self.assertEqual(result['status'], 'unknown')

    def test_tilted_pose_accepts_brighter_marker_at_observed_q1(self):
        hsv = cv2.cvtColor(self.tilted_frame(), cv2.COLOR_BGR2HSV)
        hsv[85:115, 385:428] = (30, 100, 150)
        result = tilted_marker_pair(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (618,365,552,466,790))
        self.assertEqual(result['status'], 'candidate')
        self.assertFalse(result['motion_authorized'])

    def test_tilted_pose_rejects_unobserved_q1(self):
        self.assertEqual(tilted_marker_pair(self.tilted_frame(), (620,365,552,466,790))['status'], 'unknown')

    def test_raised_marker_survives_dim_right_edge_without_glare_shift(self):
        hsv=np.zeros((360,640,3),np.uint8)
        hsv[140:175,386:422]=(30,100,150)
        whole=yellow_marker(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR),RAISED_MARKER_ROI)
        hsv[140:175,417:422]=0
        dim=yellow_marker(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR),RAISED_MARKER_ROI)
        self.assertEqual(whole['status'],'candidate')
        self.assertEqual(dim['status'],'candidate')
        self.assertLess(abs(whole['center_px'][0]-dim['center_px'][0]),3)

    def test_raised_marker_rejects_two_overlapping_region_candidates(self):
        hsv=np.zeros((360,640,3),np.uint8)
        hsv[125:145,386:420]=(30,100,150)
        hsv[155:178,386:420]=(30,100,150)
        self.assertEqual(yellow_marker(cv2.cvtColor(hsv,cv2.COLOR_HSV2BGR),RAISED_MARKER_ROI)['status'],'unknown')

    def test_raised_marker_ignores_connected_left_glare(self):
        hsv = np.zeros((360, 640, 3), np.uint8)
        hsv[150:190, 385:425] = (30, 100, 150)
        plain = yellow_marker(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), RAISED_MARKER_ROI)
        hsv[150:190, 350:385] = (30, 100, 150)
        glare = yellow_marker(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), RAISED_MARKER_ROI)
        self.assertEqual(plain['status'], 'candidate')
        self.assertEqual(glare['status'], 'candidate')
        self.assertLessEqual(abs(plain['center_px'][0]-glare['center_px'][0]), 2)

    def test_raised_marker_rejects_unrelated_yellow_component(self):
        hsv = np.zeros((360, 640, 3), np.uint8)
        hsv[150:190, 335:375] = (30, 100, 150)
        result = yellow_marker(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), RAISED_MARKER_ROI)
        self.assertEqual(result['status'], 'unknown')
    def frame(self):
        hsv = np.zeros((200, 400, 3), np.uint8)
        hsv[70:100, 55:85] = (150, 100, 150)
        hsv[73:103, 285:315] = (30, 80, 150)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def test_finds_measured_color_pair(self):
        result = midpoint(self.frame(), (20, 40, 110, 100), (250, 40, 110, 100))
        self.assertEqual(result['status'], 'candidate')
        self.assertAlmostEqual(result['midpoint_px'][0], 184.5, places=1)
        self.assertFalse(result['motion_authorized'])

    def test_red_hue_wrapping_near_zero_is_detected(self):
        hsv = cv2.cvtColor(self.frame(), cv2.COLOR_BGR2HSV)
        hsv[70:100, 55:85] = (2, 150, 150)
        result = midpoint(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR),
                          (20, 40, 110, 100), (250, 40, 110, 100))
        self.assertEqual(result['status'], 'candidate')
        self.assertFalse(result['motion_authorized'])

    def test_red_candidates_on_both_hue_sides_are_ambiguous(self):
        hsv = cv2.cvtColor(self.frame(), cv2.COLOR_BGR2HSV)
        hsv[110:140, 55:85] = (2, 150, 150)
        result = midpoint(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR),
                          (20, 40, 110, 110), (250, 40, 110, 110))
        self.assertEqual(result['status'], 'unknown')

    def test_missing_marker_is_unknown(self):
        frame = self.frame()
        frame[:, 250:] = 0
        self.assertEqual(midpoint(frame, (20, 40, 110, 100), (250, 40, 110, 100))['status'], 'unknown')

    def test_competing_marker_is_unknown(self):
        hsv = cv2.cvtColor(self.frame(), cv2.COLOR_BGR2HSV)
        hsv[110:137, 65:92] = (150, 100, 150)
        result = midpoint(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR),
                          (20, 40, 110, 100), (250, 40, 110, 100))
        self.assertEqual(result['status'], 'unknown')

    def test_marker_regions_must_not_overlap(self):
        self.assertEqual(midpoint(self.frame(), (20, 40, 300, 100),
                                  (250, 40, 110, 100))['status'], 'unknown')

    def test_yellow_can_be_found_without_red_marker(self):
        frame = self.frame()
        frame[:, :130] = 0
        result = yellow_marker(frame, (250, 40, 110, 100))
        self.assertEqual(result['status'], 'candidate')
        self.assertAlmostEqual(result['center_px'][0], 299.5, places=1)
        self.assertFalse(result['motion_authorized'])

    def test_yellow_ambiguous_components_are_rejected(self):
        hsv = cv2.cvtColor(self.frame(), cv2.COLOR_BGR2HSV)
        hsv[110:137, 285:312] = (30, 80, 150)
        result = yellow_marker(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (250, 40, 110, 100))
        self.assertEqual(result['status'], 'unknown')
