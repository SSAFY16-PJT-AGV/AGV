import threading
import time
import unittest

import numpy as np
from agv.task.onboard_servo_stages import OnboardServoStages


class Servo:
    recovery_required = False
    def __init__(self):
        self.rows = {i: {'position': p, 'goal': p, 'moving': 0, 'torque': 1,
                         'fault': 0, 'voltage': 65, 'drive': 0, 'speed': 30}
                     for i, p in [(1, 594), (2, 337), (3, 552), (4, 467), (5, 817)]}
        self.writes = []
    def read_axis(self, i, clock, deadline): return dict(self.rows[i])
    def verify_codec(self): return {'ok': True}
    def write_word(self, axis, address, value, clock, deadline):
        self.writes.append((axis, address, value))
        if address == 46: self.rows[axis]['speed'] = value


class StagesTests(unittest.TestCase):
    def test_cube_observation_expired_during_detection_is_not_used(self):
        sdk=Servo(); stop=threading.Event(); now=[100.0]
        def slow_detector(frame):
            now[0]+=2.0
            return {'status':'candidate','cube_face_center_px':[300,300]}
        stage=OnboardServoStages(sdk,stop,detector=slow_detector,clock=lambda:now[0],sleep=lambda _:None)
        stage._next_sample=lambda:None
        sample={'frame':np.zeros((360,640,3),dtype=np.uint8),'received_at':100.0,'sequence':1}
        self.assertEqual(stage._sample_with_cube(sample),(None,None))

    def test_alignment_rejects_observations_that_expire_during_processing(self):
        sdk=Servo(); stop=threading.Event(); now=[100.0]
        stage=OnboardServoStages(sdk,stop,clock=lambda:now[0],sleep=lambda _:None)
        def slow_observation(frame,anchor):
            now[0]+=2.0
            return {'cube_x':300,'band_x':400,'box_x':100,'box_score':.99}
        stage._alignment_observation=slow_observation
        stage._next_sample=lambda:{'frame':None,'received_at':now[0]}
        with self.assertRaisesRegex(ValueError,'alignment_samples_unavailable'):
            stage._stable_alignment({'frame':None,'received_at':100.0},None)

    def test_search_cannot_accept_a_detection_that_expired_during_processing(self):
        sdk=Servo(); now=[100.0]
        def slow_detector(frame):
            now[0]+=2.0
            return {'status':'candidate'}
        stage=OnboardServoStages(sdk,threading.Event(),detector=slow_detector,
                                 clock=lambda:now[0],sleep=lambda _:None)
        sample={'frame':None,'received_at':100.0,'sequence':1,'latest_frame':lambda:None}
        self.assertEqual(stage._run_lab_stage('search_target',{'op':'pick'},sample)['status'],'unknown')
        self.assertEqual(sdk.writes,[])

    def test_approach_cannot_use_tracking_that_expired_during_processing(self):
        sdk=Servo(); now=[100.0]
        stage=OnboardServoStages(sdk,threading.Event(),clock=lambda:now[0],sleep=lambda _:None)
        def slow(frame,tracker,expected_band_y=None):
            now[0]+=2.0
            return {'band_y':150}
        stage._approach_observation=slow
        stage._next_sample=lambda:None
        with self.assertRaises(ValueError):
            stage._approach_retry({'frame':None,'received_at':100.0},{})

    def test_lift_verification_rejects_a_frame_that_expired_during_comparison(self):
        sdk=Servo(); now=[100.0]
        stage=OnboardServoStages(sdk,threading.Event(),clock=lambda:now[0],sleep=lambda _:None)
        stage.pick_frame=object();stage._tracker={}
        def slow(before,after,tracker):
            now[0]+=2.0
            return [[0,-10],[0,-10]]
        stage._displacement=slow
        sample={'frame':None,'received_at':100.0,'sequence':1,'latest_frame':lambda:None}
        self.assertEqual(stage._run_lab_stage('verify_lift',{'op':'pick'},sample)['status'],'unknown')

    def setUp(self):
        self.sdk = Servo(); self.seq = 1; self.stop = threading.Event()
        self.frame = np.zeros((360, 640, 3), dtype=np.uint8)
        self.observed = []
        def detector(frame):
            x = 97 - 2.93*(self.sdk.rows[1]['position'] - 594)
            return {'status': 'candidate', 'cube_face_center_px': [x, 294],
                    'sticker_centers_px': [[x-56, 287], [x+56, 301]]}
        def marker(frame, roi):
            return {'status': 'candidate', 'center_px': [405, 239]}
        def stepper(sdk, **kw):
            axis, target = kw['axis'], kw['target']
            self.observed.append((axis, target, kw['bounds'], kw['max_step']))
            sdk.rows[axis]['position'] += 6 if target > sdk.rows[axis]['position'] else -6
            sdk.rows[axis]['goal'] = sdk.rows[axis]['position']
            return {'status':'stalled', 'last_position':sdk.rows[axis]['position'], 'hold_goal':sdk.rows[axis]['goal'],
                    'motion_command_attempted':True, 'hold':'goal read back; physical stop unverified'}
        self.stage = OnboardServoStages(self.sdk, self.stop, stepper=stepper,
                                       detector=detector, marker=marker)
        self.stage._make_box_bank = lambda frame, points: frame[285:310,320:400].copy()
        self.stage._refresh_box_bank = lambda frame, bank, expected: bank
        self.sample = {'frame': self.frame, 'sequence': 1, 'received_at': time.monotonic(),
                       'latest_frame': lambda: None}

    def test_alignment_uses_feedback_and_bounded_joint_one_steps(self):
        self.frame[305:350, 220:320] = np.random.RandomState(3).randint(0, 256, (45, 100, 3), dtype=np.uint8)
        def latest():
            self.seq += 1
            return {'frame': self.frame, 'sequence': self.seq, 'received_at': time.monotonic()}
        self.sample['latest_frame'] = latest
        self.stage._box_match = lambda frame, anchor: (270 - (self.sdk.rows[1]['position']-594)*2, .99)
        result = self.stage._run_lab_stage('align', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertTrue(all(a == 1 and bounds == (494, 648) and size == 8
                            for a, _, bounds, size in self.observed))
        self.assertLess(self.sdk.rows[1]['position'], 594)

    def test_box_bank_chooses_separate_patches_away_from_cube(self):
        rng = np.random.RandomState(12)
        for x in (20, 80, 320):
            self.frame[285:310, x:x+40] = rng.randint(0,256,(25,40,3),dtype=np.uint8)
        stage = OnboardServoStages(self.sdk, self.stop)
        bank = stage._make_box_bank(self.frame, [[300,300],[400,300]])
        self.assertEqual(len(bank), 2)
        self.assertTrue(all(item['origin'] < 200 for item in bank))

    def test_alignment_allows_large_offset_with_verified_progress(self):
        self.sdk.rows[1].update(position=514, goal=514)
        self.frame[285:310,320:400] = np.random.RandomState(13).randint(0,256,(25,80,3),dtype=np.uint8)
        self.stage._box_match = lambda frame, anchor: (360, .99)
        self.stage._sample_with_cube = lambda sample: (sample, {'sticker_centers_px': [[470,300],[600,300]]})
        self.stage._next_sample = lambda: self.sample
        def stable(sample, anchor):
            steps=(self.sdk.rows[1]['position']-514)/6
            return {'cube_x':505-12*steps,'band_x':405,'box_x':360-8*steps,'box_score':.99}
        self.stage._stable_alignment = stable
        result=self.stage._run_lab_stage('align', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertGreater(len(self.observed), 15)

    def test_box_anchor_refresh_tracks_verified_patch(self):
        rng = np.random.RandomState(43)
        patch = rng.randint(0, 255, (25,80,3), dtype=np.uint8)
        frame = np.zeros((360,640,3), dtype=np.uint8)
        frame[290:315, 260:340] = patch
        fresh = OnboardServoStages(self.sdk, self.stop)
        updated = fresh._refresh_box_anchor(frame, patch, 300)
        np.testing.assert_array_equal(updated, patch)
        with self.assertRaises(ValueError):
            fresh._refresh_box_anchor(frame, patch, 320)

    def test_box_bank_uses_agreeing_features_when_one_disappears(self):
        stage = OnboardServoStages(self.sdk, self.stop)
        bank = [{'patch': n, 'origin': 100.0*n} for n in (1,2,3)]
        def match(frame, patch):
            if patch == 3: raise ValueError('occluded')
            return 100.0*patch-8+(patch-1), .98
        stage._box_match = match
        position, score = stage._measure_box_bank(self.frame, bank)
        self.assertAlmostEqual(position, -7.5)
        self.assertGreater(score, .9)

    def test_box_bank_rejects_disagreeing_or_single_features(self):
        stage = OnboardServoStages(self.sdk, self.stop)
        bank = [{'patch': n, 'origin': 100.0*n} for n in (1,2)]
        stage._box_match = lambda frame, patch: (100.0*patch + (0 if patch == 1 else 20), .99)
        with self.assertRaises(ValueError): stage._measure_box_bank(self.frame, bank)
        with self.assertRaises(ValueError): stage._measure_box_bank(self.frame, bank[:1])

    def test_alignment_stops_after_unexpected_cube_motion(self):
        self.frame[305:350, 220:320] = np.random.RandomState(3).randint(0, 256, (45, 100, 3), dtype=np.uint8)
        def latest():
            self.seq += 1
            return {'frame': self.frame, 'sequence': self.seq, 'received_at': time.monotonic()}
        self.sample['latest_frame'] = latest
        self.stage._box_match = lambda frame, anchor: (270, .99)
        self.assertEqual(self.stage._run_lab_stage('align', {'op':'pick'}, self.sample)['status'], 'unknown')
        self.assertEqual(len(self.observed), 1)

    def test_hold_readback_may_settle_after_a_transient_rebound(self):
        rows = [dict(position=592, goal=589), dict(position=591, goal=589),
                dict(position=591, goal=589)]
        def stationary(): return {1: rows.pop(0) if len(rows) > 1 else rows[0]}
        self.stage._stationary = stationary
        row = self.stage._wait_for_hold(1, 589)
        self.assertEqual(row['position'], 591)

    def test_hold_mismatch_never_accepts_unsettled_axis(self):
        self.stage._stationary = lambda: {1: {'position': 593, 'goal': 589}}
        self.stage.sleep = lambda _: None
        with self.assertRaises(ValueError): self.stage._wait_for_hold(1, 589)

    def test_box_reference_survives_color_cast(self):
        rng = np.random.RandomState(42)
        gray = rng.randint(30, 150, (80, 550), dtype=np.uint8)
        self.frame[280:360, :550] = np.repeat(gray[:, :, None], 3, axis=2)
        anchor = self.frame[305:350, 220:320].copy()
        shifted = self.frame.copy().astype(np.int16)
        shifted[280:360, :550] += np.array([30, 5, -20], dtype=np.int16)
        shifted = np.clip(shifted, 0, 255).astype(np.uint8)
        x, score = self.stage._box_match(shifted, anchor)
        self.assertAlmostEqual(x, 270, delta=1)
        self.assertGreater(score, .9)

    def test_alignment_uses_median_of_flickering_marker(self):
        values = iter([392, 400, 392, 400, 392, 400, 392])
        self.stage._alignment_observation = lambda frame, anchor: {
            'cube_x': 240, 'band_x': next(values), 'box_x': 370, 'box_score': .95}
        self.stage._next_sample = lambda: {'frame': self.frame, 'received_at': time.monotonic()}
        result = self.stage._stable_alignment({'frame': self.frame, 'received_at': time.monotonic()}, None)
        self.assertEqual(result['band_x'], 392)
        self.assertEqual(result['cube_x'], 240)

    def test_gripper_template_tracks_downward_motion(self):
        rng = np.random.RandomState(4)
        patch = rng.randint(0, 255, (40, 40), dtype=np.uint8)
        tracker = {'band_template': (400, 165, patch)}
        self.frame[205:245, 382:422] = np.repeat(patch[:, :, None], 3, axis=2)
        self.assertEqual(self.stage._band_template_position(self.frame, tracker), (402, 225))
        with self.assertRaises(ValueError):
            self.stage._band_template_position(self.frame, tracker, expected_y=185)

    def test_gripper_pivot_tracks_rigid_motion_despite_distinct_background(self):
        rng = np.random.RandomState(22)
        p1 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        p2 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        tracker = {'band_template': (400, 165, None),
                   'pivot_templates': [(420, 100, p1), (420, 130, p2)]}
        self.frame[108:132, 410:434] = np.repeat(p1[:, :, None], 3, axis=2)
        self.frame[138:162, 410:434] = np.repeat(p2[:, :, None], 3, axis=2)
        self.assertTrue(hasattr(self.stage, '_pivot_template_position'))
        try:
            result = self.stage._pivot_template_position(self.frame, tracker, 185)
        except ValueError as exc:
            self.fail('agreeing pivot features should be accepted: ' + str(exc))
        self.assertEqual(result, (402, 185))

    def test_gripper_pivot_rejects_inconsistent_features(self):
        rng = np.random.RandomState(23)
        p1 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        p2 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        tracker = {'band_template': (400, 165, None),
                   'pivot_templates': [(420, 100, p1), (420, 130, p2)]}
        self.frame[108:132, 410:434] = np.repeat(p1[:, :, None], 3, axis=2)
        self.frame[143:167, 410:434] = np.repeat(p2[:, :, None], 3, axis=2)
        self.assertTrue(hasattr(self.stage, '_pivot_template_position'))
        with self.assertRaises(ValueError):
            self.stage._pivot_template_position(self.frame, tracker, 185)

    def test_gripper_pivot_allows_one_weaker_but_agreeing_match(self):
        rng = np.random.RandomState(101)
        p1 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        n1 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        p2 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        n2 = rng.randint(0, 255, (24, 24), dtype=np.uint8)
        low = (.55*p1 + .45*n1).astype(np.uint8)
        high = (.65*p2 + .35*n2).astype(np.uint8)
        tracker = {'band_template': (400, 165, None),
                   'pivot_templates': [(420, 100, p1), (420, 130, p2)]}
        self.frame[108:132, 410:434] = np.repeat(low[:, :, None], 3, axis=2)
        self.frame[138:162, 410:434] = np.repeat(high[:, :, None], 3, axis=2)
        try:
            result = self.stage._pivot_template_position(self.frame, tracker, 185)
        except ValueError as exc:
            self.fail('agreeing pivot features should be accepted: ' + str(exc))
        self.assertEqual(result, (402, 185))

    def test_approach_retries_a_fresh_frame_for_gripper_occlusion(self):
        calls = []
        def observation(frame, tracker, expected_band_y=None):
            calls.append(expected_band_y)
            if len(calls) == 1: raise ValueError('gripper_template_unavailable')
            return {'band_y': 185}
        self.stage._approach_observation = observation
        self.stage._next_sample = lambda: {'frame': self.frame, 'received_at': time.monotonic()}
        result = self.stage._approach_retry({'frame': self.frame, 'received_at': time.monotonic()}, {}, expected_band_y=185)
        self.assertEqual(result['band_y'], 185)
        self.assertEqual(calls, [185, 185])

    def test_lift_displacement_with_clipped_search_but_full_templates(self):
        rng=np.random.RandomState(303)
        before=rng.randint(0,256,(360,640,3),dtype=np.uint8)
        after=before.copy(); templates=[]
        for x,y in ((220,325),(365,325)):
            patch=before[y-15:y+15,x-15:x+15].copy()
            templates.append((x,y,patch))
            after[y-23:y+7,x-15:x+15]=patch
        tracker={'templates':templates,'box':before[285:310,440:520].copy()}
        self.assertEqual(self.stage._displacement(before,after,tracker),[[0,-8],[0,-8]])

    def test_approach_tracker_allows_complete_search_window_near_bottom(self):
        rng = np.random.RandomState(302)
        frame = rng.randint(20, 230, (360, 640, 3), dtype=np.uint8)
        self.stage._detector = lambda image: {
            'status':'candidate', 'sticker_centers_px':[[230, 320], [365, 325]]}
        self.stage._marker = lambda image, roi: {'status':'candidate', 'center_px':[400, 160]}
        tracker = self.stage._prepare_approach(frame)
        self.assertEqual(len(tracker['templates']), 2)
        self.stage._detector = lambda image: {
            'status':'candidate', 'sticker_centers_px':[[230, 320], [365, 331]]}
        with self.assertRaisesRegex(ValueError, 'sticker_too_close_to_edge'):
            self.stage._prepare_approach(frame)

    def test_approach_anchor_uses_stable_area_when_left_texture_changes(self):
        rng = np.random.RandomState(301)
        frame = rng.randint(20, 230, (360, 640, 3), dtype=np.uint8)
        self.stage._detector = lambda image: {
            'status': 'candidate', 'sticker_centers_px': [[230, 303], [365, 313]]}
        self.stage._marker = lambda image, roi: {'status': 'candidate', 'center_px': [400, 160]}
        tracker = self.stage._prepare_approach(frame)
        changed = frame.copy()
        changed[305:350, :100] = 100
        x, score = self.stage._box_match(changed, tracker['box'])
        self.assertAlmostEqual(x, 480, delta=1)
        self.assertGreater(score, .9)

    def test_approach_accepts_half_pixel_rounding_inside_five_pixel_tolerance(self):
        self.stage._prepare_approach = lambda frame: object()
        self.stage._approach_observation = lambda frame, tracker, expected_band_y=None: {
            'cube_x': 292, 'cube_y': 320.5, 'band_x': 409, 'band_y': 278, 'box_x': 480}
        self.stage._next_sample = lambda: self.sample
        self.sdk.rows[2].update(position=321, goal=319)
        result = self.stage._run_lab_stage('approach', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertEqual(self.observed, [])

    def test_approach_moves_q2_using_observed_marker_height(self):
        self.sdk.rows[2].update(position=370, goal=370)
        def latest():
            self.seq += 1
            return {'frame': self.frame, 'sequence': self.seq, 'received_at': time.monotonic()}
        self.sample['latest_frame'] = latest
        self.stage._prepare_approach = lambda frame: object()
        self.stage._approach_observation = lambda frame, tracker, expected_band_y=None: {
            'cube_x': 305, 'cube_y': 294, 'band_x': 405,
            'band_y': 165+(365-self.sdk.rows[2]['position'])*2.07, 'box_x': 100}
        result = self.stage._run_lab_stage('approach', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertLess(self.sdk.rows[2]['position'], 370)
        self.assertTrue(all(a == 2 and bounds == (300, 410) and size == 16
                            for a, _, bounds, size in self.observed))

    def test_approach_corrects_small_height_overshoot_with_feedback(self):
        self.sdk.rows[2].update(position=330, goal=330)
        self.stage._prepare_approach = lambda frame: object()
        self.stage._next_sample = lambda: {'frame': self.frame, 'received_at': time.monotonic()}
        self.stage._approach_observation = lambda frame, tracker, expected_band_y=None: {
            'cube_x': 305, 'cube_y': 300, 'band_x': 405,
            'band_y': 271-2.07*(self.sdk.rows[2]['position']-330), 'box_x': 100}
        result = self.stage._run_lab_stage('approach', {'op': 'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertGreater(self.observed[0][1], 330)

    def test_upward_height_correction_requests_more_than_observed_deadband(self):
        self.sdk.rows[2].update(position=330, goal=330)
        self.stage._prepare_approach = lambda frame: object()
        self.stage._next_sample = lambda: {'frame': self.frame, 'received_at': time.monotonic()}
        self.stage._approach_observation = lambda frame, tracker, expected_band_y=None: {
            'cube_x':305, 'cube_y':300, 'band_x':405,
            'band_y':270-2.07*(self.sdk.rows[2]['position']-330), 'box_x':100}
        self.stage._run_lab_stage('approach', {'op':'pick'}, self.sample)
        self.assertGreaterEqual(self.observed[0][1]-330, 15)

    def test_clearance_uses_read_back_hold_goal_not_position(self):
        def rebound(sdk, **kw):
            row = sdk.rows[2]; row['position'] += 6; row['goal'] = row['position']+1
            return {'status':'stalled', 'last_position':row['position'], 'hold_goal':row['goal'],
                    'motion_command_attempted':True, 'hold':'goal read back; physical stop unverified'}
        self.stage._stepper = rebound
        self.assertEqual(self.stage._run_lab_stage('raise_clearance', {'op':'pick'}, self.sample)['status'], 'observed')

    def test_approach_rejects_large_height_overshoot(self):
        self.stage._prepare_approach = lambda frame: object()
        self.stage._approach_observation = lambda frame, tracker, expected_band_y=None: {
            'cube_x': 305, 'cube_y': 300, 'band_x': 405, 'band_y': 290, 'box_x': 100}
        result = self.stage._run_lab_stage('approach', {'op': 'pick'}, self.sample)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(self.observed, [])

    def test_raises_with_bounded_feedback_steps(self):
        result = self.stage._run_lab_stage('raise_clearance', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertGreaterEqual(self.sdk.rows[2]['position'], 365)
        self.assertTrue(all(a == 2 and bounds == (300, 410) and size == 16
                            for a, _, bounds, size in self.observed))

    def test_clearance_reached_on_last_step_is_accepted(self):
        def slow_step(sdk, **kw):
            self.observed.append(kw['target'])
            row = sdk.rows[2]
            row['position'] += 5
            row['goal'] = row['position']
            return {'status': 'stalled', 'last_position': row['position'], 'hold_goal': row['goal'],
                    'motion_command_attempted': True,
                    'hold': 'goal read back; physical stop unverified'}
        self.stage._stepper = slow_step
        result = self.stage._run_lab_stage('raise_clearance', {'op':'pick'}, self.sample)
        self.assertEqual(result, {'status':'observed', 'position':367})
        self.assertEqual(len(self.observed), 6)

    def test_clearance_from_lower_pose_allows_observed_bounded_progress(self):
        self.sdk.rows[2].update(position=333, goal=333)
        def slow_step(sdk, **kw):
            self.observed.append(kw['target'])
            row = sdk.rows[2]; row['position'] += 5; row['goal'] = row['position']
            return {'status':'stalled','last_position':row['position'],'hold_goal':row['goal'],
                    'motion_command_attempted':True,'hold':'goal read back; physical stop unverified'}
        self.stage._stepper = slow_step
        self.assertEqual(self.stage._run_lab_stage('raise_clearance', {'op':'pick'}, self.sample)['status'], 'observed')

    def test_unresponsive_axis_aborts_without_repeating(self):
        def frozen(sdk, **kw):
            self.observed.append(kw['target'])
            return {'status':'stalled', 'last_position':337, 'motion_command_attempted':True,
                    'hold':'goal read back; physical stop unverified'}
        self.stage._stepper = frozen
        self.assertEqual(self.stage._run_lab_stage('raise_clearance', {'op':'pick'}, self.sample)['status'], 'unknown')
        self.assertEqual(len(self.observed), 1)

    def test_closed_gripper_rejects_start(self):
        self.sdk.rows[4]['position'] = 430
        self.assertEqual(self.stage._run_lab_stage('verify_empty', {'op':'pick'}, self.sample)['status'], 'unknown')
        self.assertEqual(self.observed, [])

    def test_pick_preflight_initializes_unset_gripper_speed(self):
        self.sdk.rows[4]['speed'] = 0
        result = self.stage._run_lab_stage('verify_empty', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertEqual(self.sdk.writes, [(4, 46, 20)])
        self.assertEqual(self.sdk.rows[4]['goal'], 467)

    def test_pick_preflight_fails_when_gripper_speed_readback_is_wrong(self):
        self.sdk.rows[4]['speed'] = 0
        self.sdk.write_word = lambda *args: None
        result = self.stage._run_lab_stage('verify_empty', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'unknown')

    def test_pick_preflight_identifies_disabled_torque_without_motion(self):
        self.sdk.rows[2]['torque'] = 0
        self.sdk.rows[5]['torque'] = 0
        result = self.stage._run_lab_stage('verify_empty', {'op': 'pick'}, self.sample)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('torque_disabled_axes:2,5', result['reason'])
        self.assertEqual(self.observed, [])

    def test_empty_check_retries_a_fresh_frame_after_marker_dropout(self):
        calls = []
        def detector(frame):
            calls.append(1)
            return {'status': 'unknown' if len(calls) == 1 else 'candidate'}
        self.stage._detector = detector
        def latest():
            self.seq += 1
            return {'frame': self.frame, 'sequence': self.seq, 'received_at': time.monotonic()}
        self.sample['latest_frame'] = latest
        self.assertEqual(self.stage._run_lab_stage('verify_empty', {'op':'pick'}, self.sample)['status'], 'observed')
        self.assertEqual(len(calls), 2)

    def test_search_reports_missing_candidate(self):
        self.stage._detector = lambda frame: {'status':'unknown'}
        self.assertEqual(self.stage._run_lab_stage('find_target', {'op':'pick'}, self.sample)['status'], 'unknown')
        self.assertEqual(self.observed, [])

    def test_search_finds_clipped_cube_with_verified_small_turn(self):
        self.stage._detector = lambda frame: (
            {'status':'candidate','sticker_centers_px':[[15,300],[108,310]]}
            if self.sdk.rows[1]['position'] <= 588 else {'status':'unknown'})
        self.stage._edge_detector = lambda frame: {'status':'candidate','direction':-1,
                                                  'visible_x':90}
        self.stage._next_sample = lambda: self.sample
        result = self.stage._run_lab_stage('search_target', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertTrue(any(axis == 1 for axis, *_ in self.observed))
        self.assertGreaterEqual(self.sdk.rows[2]['position'],365)

    def test_search_with_no_unambiguous_edge_hint_never_moves(self):
        self.stage._detector = lambda frame: {'status':'unknown'}
        self.stage._edge_detector = lambda frame: {'status':'unknown'}
        self.assertEqual(self.stage._run_lab_stage('search_target', {'op':'pick'}, self.sample)['status'],'unknown')
        self.assertEqual(self.observed, [])

    def test_raised_search_excludes_lower_yellow_glare(self):
        self.stage._marker = lambda frame, roi: (
            {'status': 'candidate', 'center_px': [399, 160]}
            if roi == (325, 70, 125, 150) else {'status': 'unknown'})
        self.assertEqual(self.stage._run_lab_stage('find_target', {'op': 'pick'}, self.sample)['status'], 'observed')

    def test_unimplemented_stage_never_reports_success(self):
        self.assertEqual(self.stage._run_lab_stage('unknown_stage', {'op':'pick'}, self.sample)['status'], 'unknown')

    def test_contact_plateau_is_followed_by_short_lift(self):
        self.sdk.rows[2].update(position=329, goal=329)
        self.stage.approach_position = 329
        self.stage._tracker = object()
        calls = []
        def grip(sdk, **kw):
            calls.append(kw['target'])
            if len(calls) == 1: sdk.rows[4].update(position=461, goal=461)
            return {'status':'stalled', 'last_position':sdk.rows[4]['position'], 'hold_goal':sdk.rows[4]['goal'],
                    'motion_command_attempted':True, 'hold':'goal read back; physical stop unverified'}
        self.stage._gripper = grip
        self.stage._next_sample = lambda: {'frame': self.frame.copy()}
        self.assertEqual(self.stage._run_lab_stage('close', {'op':'pick'}, self.sample)['status'], 'observed')
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.stage._run_lab_stage('lift', {'op':'pick'}, self.sample)['status'], 'observed')
        self.assertGreaterEqual(self.sdk.rows[2]['position'], 339)

    def test_lift_reference_is_captured_after_gripper_closes(self):
        self.stage.approach_position = 329
        self.stage._tracker = object()
        self.sdk.rows[4].update(position=426, goal=426)
        after = self.frame.copy(); after[0, 0, 0] = 93
        def grip(sdk, **kw):
            sdk.rows[4].update(position=423, goal=423)
            return {'status':'stalled', 'last_position':423, 'hold_goal':423,
                    'motion_command_attempted':True, 'hold':'goal read back; physical stop unverified'}
        self.stage._gripper = grip
        self.stage._next_sample = lambda: {'frame': after.copy()}
        result = self.stage._run_lab_stage('close', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertEqual(int(self.stage.pick_frame[0, 0, 0]), 93)

    def test_close_accepts_confirmed_hold_goal_with_one_tick_position_difference(self):
        self.stage.approach_position = 329
        self.stage._tracker = object()
        self.sdk.rows[4].update(position=426, goal=426)
        def grip(sdk, **kw):
            sdk.rows[4].update(position=423, goal=424)
            return {'status':'stalled','last_position':423,'hold_goal':424,
                    'motion_command_attempted':True,'hold':'goal read back; physical stop unverified'}
        self.stage._gripper = grip
        self.stage._next_sample = lambda: {'frame':self.frame.copy()}
        self.assertEqual(self.stage._run_lab_stage('close', {'op':'pick'}, self.sample)['status'],'observed')

    def test_lift_reached_on_last_step_is_accepted(self):
        self.sdk.rows[2].update(position=329, goal=329)
        self.stage.approach_position = 329
        self.stage.pick_frame = self.frame.copy()
        def slow(sdk, **kw):
            row = sdk.rows[2]; row['position'] += 4; row['goal'] = row['position']
            return {'status':'stalled','last_position':row['position'],'hold_goal':row['goal'],
                    'motion_command_attempted':True,'hold':'goal read back; physical stop unverified'}
        self.stage._stepper = slow
        self.assertEqual(self.stage._run_lab_stage('lift', {'op':'pick'}, self.sample)['status'], 'observed')

    def test_one_sided_lift_never_claims_lift_observed(self):
        self.stage._tracker = object()
        self.stage.pick_frame = self.frame.copy()
        self.stage._displacement = lambda *args: [[0, -10], [0, 0]]
        result = self.stage._run_lab_stage('verify_lift', {'op':'pick'}, self.sample)
        self.assertEqual(result['status'], 'unknown')

    def test_release_verification_rejects_moved_cube(self):
        self.stage._tracker = object()
        self.stage.return_frame = self.frame.copy()
        self.stage._displacement = lambda *args: [[0, -9], [0, -9]]
        self.assertEqual(self.stage._run_lab_stage('verify_release', {'op':'place'}, self.sample)['status'], 'unknown')

    def test_lower_and_open_uses_measured_feedback(self):
        self.sdk.rows[2].update(position=341, goal=341)
        self.sdk.rows[4].update(position=428, goal=428)
        self.stage.approach_position = 329
        self.stage.return_frame = self.frame.copy()
        def release(sdk, stop, **kwargs):
            sdk.rows[4]['position'] += 6
            sdk.rows[4]['goal'] = sdk.rows[4]['position']
            return {'status':'plateau_observed'}
        self.stage._release = release
        self.assertEqual(self.stage._run_lab_stage('lower', {'op':'place'}, self.sample)['status'], 'observed')
        self.assertLessEqual(abs(self.sdk.rows[2]['position']-329), 3)
        self.assertEqual(self.stage._run_lab_stage('release', {'op':'place'}, self.sample)['status'], 'observed')
        self.assertGreaterEqual(self.sdk.rows[4]['position'], 465)

    def test_release_accepts_target_reached_on_final_allowed_step(self):
        self.sdk.rows[4].update(position=425, goal=425)
        self.stage.return_frame = self.frame.copy()
        def release(sdk, stop, **kwargs):
            sdk.rows[4]['position'] += 4
            sdk.rows[4]['goal'] = sdk.rows[4]['position']
            return {'status':'plateau_observed'}
        self.stage._release = release
        result = self.stage._run_lab_stage('release', {'op':'place'}, self.sample)
        self.assertEqual(result['status'], 'observed')
        self.assertEqual(result['position'], 465)


if __name__ == '__main__': unittest.main()
