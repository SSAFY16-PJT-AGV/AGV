import unittest
from pathlib import Path
import cv2
import numpy as np
from agv.task.two_view_candidates import front_sticker_pair, yellow_band, side_supported_face, YellowBandTracker

class TwoViewCandidatesTests(unittest.TestCase):
    def test_tilted_stickers_with_lit_dark_face_remain_a_candidate(self):
        im = np.full((360, 640, 3), 180, np.uint8)
        cv2.rectangle(im, (25, 220), (170, 346), (94, 94, 94), -1)
        cv2.rectangle(im, (48, 275), (137, 305), (70, 70, 70), -1)
        cv2.rectangle(im, (27, 277), (47, 296), (178, 178, 178), -1)
        cv2.rectangle(im, (138, 289), (166, 313), (178, 178, 178), -1)
        self.assertEqual(front_sticker_pair(im, (0, 200, 220, 155))['status'], 'unknown')
        result = front_sticker_pair(im, (0, 200, 220, 155), max_face_brightness=105)
        self.assertEqual(result['status'], 'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0], 95, delta=3)
        self.assertFalse(result['motion_authorized'])

    def test_relaxed_face_threshold_requires_small_explicit_roi(self):
        im = np.full((360, 640, 3), 80, np.uint8)
        with self.assertRaises(ValueError):
            front_sticker_pair(im, max_face_brightness=105)
        with self.assertRaises(ValueError):
            front_sticker_pair(im, (0, 0, 640, 360), max_face_brightness=105)

    def test_relaxed_scan_rejects_reflection_outside_cube_face(self):
        im = np.full((360, 640, 3), 145, np.uint8)
        cv2.rectangle(im, (25, 220), (170, 346), (88, 88, 88), -1)
        cv2.rectangle(im, (53, 279), (135, 303), (70, 70, 70), -1)
        cv2.rectangle(im, (29, 273), (52, 298), (190, 190, 190), -1)
        cv2.rectangle(im, (136, 287), (169, 315), (190, 190, 190), -1)
        cv2.rectangle(im, (173, 272), (197, 288), (190, 190, 190), -1)
        result = front_sticker_pair(im, (0, 160, 220, 200), max_face_brightness=105)
        self.assertEqual(result['status'], 'candidate')
        self.assertLess(result['sticker_centers_px'][1][0], 165)
        self.assertFalse(result['motion_authorized'])

    def test_front_pair_with_dark_face(self):
        im=np.full((360,640,3),80,np.uint8)
        cv2.rectangle(im,(420,130),(550,250),(25,25,25),-1)
        cv2.rectangle(im,(440,200),(457,217),(170,170,170),-1)
        cv2.rectangle(im,(521,202),(538,219),(170,170,170),-1)
        result=front_sticker_pair(im)
        self.assertEqual(result['status'],'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0],489,delta=3)
        self.assertFalse(result['motion_authorized'])
    def test_front_rejects_missing_and_multiple_pairs(self):
        im=np.full((360,640,3),25,np.uint8)
        self.assertEqual(front_sticker_pair(im)['status'],'unknown')
        for x in (80,160,320,400):cv2.rectangle(im,(x,200),(x+16,216),(180,180,180),-1)
        self.assertEqual(front_sticker_pair(im)['status'],'unknown')
    def test_dark_stripe_reflections_are_not_a_cube(self):
        im=np.full((360,640,3),120,np.uint8)
        cv2.rectangle(im,(250,135),(420,165),(25,25,25),-1)
        cv2.rectangle(im,(264,140),(280,156),(180,180,180),-1)
        cv2.rectangle(im,(394,142),(410,158),(180,180,180),-1)
        self.assertEqual(front_sticker_pair(im)['status'],'unknown')
    def test_recorded_ambiguous_frame_is_rejected_if_available(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'q1_alignb_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        self.assertIsNotNone(im)
        result=front_sticker_pair(im[:, im.shape[1]//2:])
        self.assertEqual(result['status'],'unknown')
    def test_recorded_pair_survives_glare_and_different_sticker_exposures(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'newcube_yaw_g_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        self.assertIsNotNone(im)
        result=front_sticker_pair(im[:, im.shape[1]//2:])
        self.assertEqual(result['status'],'candidate')
        self.assertAlmostEqual(result['sticker_centers_px'][0][0],231,delta=4)
        self.assertAlmostEqual(result['sticker_centers_px'][1][0],395,delta=4)
        self.assertFalse(result['motion_authorized'])
    def test_recorded_clipped_target_is_rejected_if_available(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'visible_cube_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        self.assertIsNotNone(im)
        self.assertEqual(front_sticker_pair(im)['status'],'unknown')
    def test_recorded_near_cube_pair(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'newcube_lower_f_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        result=front_sticker_pair(im[:,im.shape[1]//2:])
        self.assertEqual(result['status'],'candidate')
        self.assertAlmostEqual(result['cube_face_center_px'][0],306,delta=5)
    def test_recorded_stickers_under_cool_lighting(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'current_close_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        result=front_sticker_pair(im[:,im.shape[1]//2:])
        self.assertEqual(result['status'],'candidate')
        self.assertAlmostEqual(result['sticker_centers_px'][0][0],224,delta=5)
        self.assertAlmostEqual(result['sticker_centers_px'][1][0],389,delta=5)
        self.assertFalse(result['motion_authorized'])
    def test_recorded_held_cube_with_illuminated_face(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'held_current_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        # Another plausible pair is visible in the background; reject an
        # unbounded search and use only an independently selected target ROI.
        self.assertEqual(front_sticker_pair(im)['status'],'unknown')
        result=front_sticker_pair(im,(180,180,230,150))
        self.assertEqual(result['status'],'candidate')
        self.assertAlmostEqual(result['sticker_centers_px'][0][0],218,delta=5)
        self.assertAlmostEqual(result['sticker_centers_px'][1][0],378,delta=5)
        self.assertFalse(result['motion_authorized'])
    def test_recorded_clipped_background_reflection_not_pair(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'return_home_e_FRONT.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        im=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        result=front_sticker_pair(im[:,im.shape[1]//2:])
        if result['status']=='candidate':
            self.assertGreater(result['cube_face_center_px'][0],200)
    def test_yellow_band_and_competing_candidate(self):
        im=np.full((360,640,3),40,np.uint8)
        cv2.rectangle(im,(380,170),(420,210),(0,220,220),-1)
        out=yellow_band(im,(100,120,370,145))
        self.assertEqual(out['status'],'candidate')
        self.assertAlmostEqual(out['center_px'][0],400,delta=2)
        cv2.rectangle(im,(180,170),(220,210),(0,220,220),-1)
        self.assertEqual(yellow_band(im,(100,120,370,145))['status'],'unknown')
    def test_tracker_follows_small_motion_and_latches_loss(self):
        im=np.full((360,640,3),40,np.uint8)
        cv2.rectangle(im,(365,190),(385,210),(0,220,220),-1)
        tracker=YellowBandTracker((350,170,55,65),40,45,10)
        self.assertEqual(tracker.initialize(im)['status'],'tracking')
        shifted=np.full_like(im,40)
        cv2.rectangle(shifted,(370,190),(390,210),(0,220,220),-1)
        result=tracker.step(shifted)
        self.assertEqual(result['status'],'tracking')
        self.assertAlmostEqual(result['center_px'][0],380,delta=2)
        ambiguous=shifted.copy()
        cv2.rectangle(ambiguous,(345,190),(365,210),(0,220,220),-1)
        self.assertEqual(tracker.step(ambiguous)['status'],'lost')
        self.assertEqual(tracker.step(shifted)['status'],'lost')
    def test_tracker_on_recorded_side_pair_if_available(self):
        path=Path(__file__).resolve().parent.parent/'vision_inspection'/'q3_reframea_SIDE.jpg'
        if not path.exists(): self.skipTest('recorded frame is not available')
        pair=cv2.imdecode(np.fromfile(path,dtype=np.uint8),cv2.IMREAD_COLOR)
        self.assertIsNotNone(pair)
        half=pair.shape[1]//2
        tracker=YellowBandTracker((50,50,240,200),100,85,50)
        before=tracker.initialize(pair[:,:half])
        after=tracker.step(pair[:,half:])
        self.assertEqual(before['status'],'tracking')
        self.assertEqual(after['status'],'tracking')
        self.assertAlmostEqual(after['center_px'][0]-before['center_px'][0],13.85,delta=3)
        self.assertFalse(after['motion_authorized'])
    def test_side_support_edge_and_clipping(self):
        im=np.full((720,1280,3),150,np.uint8)
        cv2.rectangle(im,(460,320),(720,570),(20,20,20),-1)
        out=side_supported_face(im)
        self.assertEqual(out['status'],'candidate')
        self.assertAlmostEqual(out['face_horizontal_center_px'],590,delta=5)
        clipped=np.full((720,1280,3),150,np.uint8)
        cv2.rectangle(clipped,(640,320),(1050,719),(20,20,20),-1)
        self.assertEqual(side_supported_face(clipped)['status'],'unknown')
    def test_invalid_input_fails_without_target(self):
        for fn in (front_sticker_pair,yellow_band,side_supported_face):
            self.assertEqual(fn(None)['status'],'unknown')

if __name__=='__main__':unittest.main()
