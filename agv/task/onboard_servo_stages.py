"""Physical SDK stage adapter for a limited onboard-camera trial.

Stages report 2D image evidence, not physical contact or 3D path verification.
SDK calls may block and a goal readback does not prove a physical stop.
"""
import threading
import time
import math
import cv2
import numpy as np

from .visual_joint_step import execute_joint_step
from .onboard_sticker_scan import locate_work_surface_cube, locate_clipped_cube_hint
from .onboard_gripper_bands import RAISED_MARKER_ROI, yellow_marker
from .onboard_gripper_step import close_step
from .practice_release_newcube import run_release
from .target_binding import validate_target
from .onboard_command_cycle import OnboardCommandCycle


class OnboardServoStages(object):
    def __init__(self, sdk, stop, stepper=execute_joint_step,
                 detector=locate_work_surface_cube, marker=yellow_marker,
                 clock=time.monotonic, sleep=time.sleep, record=None, calibration=None,
                 observe_target=None, shelf_stage=None):
        self.calibration, self.observe_target = calibration, observe_target
        self.shelf_stage = shelf_stage
        if (not isinstance(stop, threading.Event) or
                not all(callable(x) for x in (stepper, detector, marker, clock, sleep)) or
                (record is not None and not callable(record))):
            raise ValueError('SDK, stop and callbacks required')
        self.sdk, self.stop = sdk, stop
        self._stepper, self._detector, self._marker = stepper, detector, marker
        self.clock, self.sleep, self.record = clock, sleep, record or (lambda event: None)
        self._sequence = -1
        self._latest = None
        self._gripper, self._release = close_step, run_release
        self._edge_detector = locate_clipped_cube_hint

    def _row(self, axis):
        start = self.clock()
        row = self.sdk.read_axis(axis, self.clock, start + .5)
        if self.clock() - start > .5 or not isinstance(row, dict):
            raise RuntimeError('servo read unavailable')
        return row

    def _stationary(self):
        for _ in range(6):
            rows = {i: self._row(i) for i in range(1, 6)}
            disabled = [str(i) for i, row in rows.items() if row.get('torque') == 0]
            if disabled:
                self.record({'kind': 'torque_preflight', 'disabled_axes': list(disabled),
                             'time': self.clock()})
                raise ValueError('torque_disabled_axes:' + ','.join(disabled))
            if any(r.get('torque') != 1 or r.get('fault') != 0 or
                   r.get('voltage', 0) <= 55 or (r.get('drive', 1023) & 1023) >= 300
                   for r in rows.values()):
                raise ValueError('invalid servo state')
            if all(r.get('moving') == 0 for r in rows.values()):
                return rows
            self.sleep(.1)
        raise ValueError('servo did not settle')

    def _wait_for_hold(self, axis, expected):
        stable = 0
        for _ in range(10):
            if self.stop.is_set(): raise ValueError('stopped')
            row = self._stationary()[axis]
            self.record({'kind': 'hold_validation', 'axis': axis,
                         'expected_goal': expected, 'sample': dict(row), 'time': self.clock()})
            if row.get('goal') != expected:
                raise ValueError('hold_goal_changed')
            if abs(row['position']-expected) <= 2:
                stable += 1
                if stable >= 2:return row
            else:stable = 0
            self.sleep(.15)
        raise ValueError('hold_position_not_settled')

    def _next_sample(self):
        end = self.clock() + 1
        while self.clock() < end and not self.stop.is_set():
            sample = self._latest() if self._latest is not None else None
            if (isinstance(sample, dict) and type(sample.get('sequence')) is int and
                    sample['sequence'] > self._sequence and
                    0 <= self.clock() - sample.get('received_at', 0) <= 1):
                self._sequence = sample['sequence']
                return sample
            self.sleep(.02)
        return None

    def _frame(self):
        sample = self._next_sample()
        if sample is None: return None
        ok, jpeg = cv2.imencode('.jpg', sample['frame'])
        if not ok: return None
        return {'jpeg': jpeg.tobytes(), 'received_at': sample['received_at'],
                'sequence': sample['sequence']}

    def _sample_fresh(self, sample):
        if not isinstance(sample, dict): return False
        stamp = sample.get('received_at')
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            return False
        age = self.clock() - stamp
        return math.isfinite(age) and 0 <= age <= 1

    def _sample_with_cube(self, sample):
        # A single frame may lose a sticker at a segmentation threshold. Only
        # accept a complete, unambiguous detection, retrying fresh frames.
        for _ in range(6):
            if sample is None: break
            cube = self._detector(sample['frame'])
            if cube.get('status') == 'candidate' and self._sample_fresh(sample): return sample, cube
            sample = self._next_sample()
        return None, None

    def _box_match(self, frame, anchor):
        # The onboard camera's white balance changes independently of the
        # box texture. Compare luminance while retaining uniqueness checks.
        search = cv2.cvtColor(frame[280:360, 0:550], cv2.COLOR_BGR2GRAY)
        template = cv2.cvtColor(anchor, cv2.COLOR_BGR2GRAY)
        scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, best, _, (x, y) = cv2.minMaxLoc(scores)
        h, w = anchor.shape[:2]
        scores[max(0, y-h//2):min(scores.shape[0], y+h//2+1),
               max(0, x-w//2):min(scores.shape[1], x+w//2+1)] = -1
        _, second, _, _ = cv2.minMaxLoc(scores)
        margin = best-second
        if np.isfinite(best) and best >= .9 and .08 <= margin < .1:
            # When luminance candidates are close, require an independent
            # edge match to agree in position and be distinctive as well.
            edge_search = cv2.Sobel(search, cv2.CV_32F, 1, 1)
            edge_template = cv2.Sobel(template, cv2.CV_32F, 1, 1)
            edges = cv2.matchTemplate(edge_search, edge_template, cv2.TM_CCOEFF_NORMED)
            _, edge_best, _, (ex, ey) = cv2.minMaxLoc(edges)
            edges[max(0, ey-h//2):min(edges.shape[0], ey+h//2+1),
                  max(0, ex-w//2):min(edges.shape[1], ex+w//2+1)] = -1
            _, edge_second, _, _ = cv2.minMaxLoc(edges)
            if (np.isfinite(edge_best) and edge_best >= .25 and edge_best-edge_second >= .1 and
                    abs(ex-x) <= 3 and abs(ey-y) <= 3):
                return x + w/2.0, float(best)
        if not np.isfinite(best) or best < .88 or margin < .1:
            raise ValueError('box_reference_unavailable')
        return x + w/2.0, float(best)

    def _refresh_box_anchor(self, frame, anchor, expected_x):
        matched_x, _ = self._box_match(frame, anchor)
        if abs(matched_x-expected_x) > 6:
            raise ValueError('box_refresh_position_mismatch')
        search = cv2.cvtColor(frame[280:360, 0:550], cv2.COLOR_BGR2GRAY)
        template = cv2.cvtColor(anchor, cv2.COLOR_BGR2GRAY)
        scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, _, _, (x, y) = cv2.minMaxLoc(scores)
        h, w = anchor.shape[:2]
        refreshed = frame[280+y:280+y+h, x:x+w].copy()
        if refreshed.shape != anchor.shape:
            raise ValueError('box_refresh_outside_frame')
        self._box_match(frame, refreshed)
        return refreshed

    def _make_box_bank(self, frame, points):
        left = min(p[0] for p in points)-20
        right = max(p[0] for p in points)+20
        bank = []
        for x in range(20, 501, 60):
            if max(x, left) < min(x+40, right): continue
            patch = frame[285:310, x:x+40].copy()
            if patch.shape != (25,40,3) or float(np.std(patch)) <= 10: continue
            try: center, _ = self._box_match(frame, patch)
            except ValueError: continue
            if abs(center-(x+20)) > 2: continue
            bank.append({'patch': patch, 'origin': center})
        if len(bank) < 2: raise ValueError('independent_box_references_missing')
        return bank

    def _measure_box_bank(self, frame, bank):
        matches = []
        for item in bank:
            try:
                center, score = self._box_match(frame, item['patch'])
                matches.append((center-item['origin'], score))
            except ValueError: pass
        if len(matches) < 2: raise ValueError('box_references_unavailable')
        groups = [[m for m in matches if abs(m[0]-seed[0]) <= 3] for seed in matches]
        groups.sort(key=len, reverse=True)
        group = groups[0]
        if len(group) < 2: raise ValueError('box_references_disagree')
        if len(groups) > 1 and len(groups[1]) == len(group):
            if abs(float(np.median([m[0] for m in group]))-
                   float(np.median([m[0] for m in groups[1]]))) > 3:
                raise ValueError('box_references_ambiguous')
        return float(np.median([m[0] for m in group])), float(np.median([m[1] for m in group]))

    def _refresh_box_bank(self, frame, bank, displacement):
        updated = []
        for item in bank:
            try:
                patch = self._refresh_box_anchor(frame, item['patch'], item['origin']+displacement)
                updated.append({'patch': patch, 'origin': item['origin']})
            except ValueError: pass
        if len(updated) < 2: raise ValueError('box_references_lost')
        self._measure_box_bank(frame, updated)
        return updated

    def _alignment_observation(self, frame, anchor):
        cube = self._detector(frame)
        band = self._marker(frame, RAISED_MARKER_ROI)
        if cube.get('status') != 'candidate' or band.get('status') != 'candidate':
            raise ValueError('target_or_marker_unavailable')
        box_x, score = (self._measure_box_bank(frame, anchor) if isinstance(anchor, list)
                        else self._box_match(frame, anchor))
        return {'cube_x': cube['cube_face_center_px'][0],
                'band_x': band['center_px'][0], 'box_x': box_x, 'box_score': score}

    def _stable_alignment(self, sample, anchor):
        observations = []
        for _ in range(7):
            if sample is None: break
            try:
                observation = self._alignment_observation(sample['frame'], anchor)
                if self._sample_fresh(sample): observations.append(observation)
            except ValueError: pass
            sample = self._next_sample()
        if len(observations) < 4: raise ValueError('alignment_samples_unavailable')
        for name, span in (('cube_x', 8), ('band_x', 12), ('box_x', 6)):
            values = [v[name] for v in observations]
            if max(values)-min(values) > span: raise ValueError('alignment_samples_unstable')
        return {name: float(np.median([v[name] for v in observations]))
                for name in ('cube_x', 'band_x', 'box_x', 'box_score')}

    def _prepare_approach(self, frame):
        cube = self._detector(frame)
        points = cube.get('sticker_centers_px') if cube.get('status') == 'candidate' else None
        if not isinstance(points, list) or len(points) != 2:
            raise ValueError('cube_stickers_missing')
        templates = []
        for point in points:
            x, y = int(round(point[0])), int(round(point[1]))
            # The later tracking search is a full 60-pixel window.
            if not 35 <= x < 605 or not 35 <= y <= 330:
                raise ValueError('sticker_too_close_to_edge')
            patch = frame[y-15:y+15, x-15:x+15].copy()
            if float(np.std(patch)) < 5: raise ValueError('sticker_texture_missing')
            templates.append((x, y, patch))
        band = self._marker(frame, RAISED_MARKER_ROI)
        if band.get('status') != 'candidate': raise ValueError('gripper_marker_unavailable')
        band_x, band_y = (int(round(v)) for v in band['center_px'])
        if not (350 <= band_x <= 430 and 90 <= band_y <= 210):
            raise ValueError('unexpected_gripper_marker')
        band_template = cv2.cvtColor(frame[band_y-20:band_y+20, band_x-20:band_x+20], cv2.COLOR_BGR2GRAY)
        if band_template.shape != (40,40) or float(np.std(band_template)) < 8:
            raise ValueError('gripper_texture_missing')
        pivot_templates = []
        for offset in (55, 65):
            x, y = band_x+20, band_y-offset
            patch = cv2.cvtColor(frame[y-12:y+12, x-12:x+12], cv2.COLOR_BGR2GRAY)
            if patch.shape != (24, 24) or float(np.std(patch)) < 8:
                raise ValueError('gripper_pivot_texture_missing')
            pivot_templates.append((x, y, patch))
        left, right = min(p[0] for p in points)-20, max(p[0] for p in points)+20
        for x, y, width, height in ((440, 285, 80, 25), (0, 305, 100, 45),
                                    (220, 305, 100, 45), (320, 305, 100, 45),
                                    (420, 305, 100, 45)):
            if max(x, left) < min(x+width, right): continue
            anchor = frame[y:y+height, x:x+width].copy()
            if anchor.shape != (height, width, 3) or float(np.std(anchor)) <= 10: continue
            try: self._box_match(frame, anchor)
            except ValueError: continue
            return {'templates': templates, 'box': anchor,
                    'band_template': (band_x, band_y, band_template),
                    'pivot_templates': pivot_templates}
        raise ValueError('independent_box_reference_missing')

    def _pivot_template_position(self, frame, tracker, expected_y=None):
        band_x, band_y, _ = tracker['band_template']
        expected_delta = 0 if expected_y is None else expected_y-band_y
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        deltas, strengths = [], []
        for x, y, patch in tracker['pivot_templates']:
            left, right = max(0, x-35), min(gray.shape[1], x+35)
            top = max(0, int(round(y+expected_delta))-27)
            bottom = min(gray.shape[0], int(round(y+expected_delta))+27)
            search = gray[top:bottom, left:right]
            if search.shape[0] < 24 or search.shape[1] < 24:
                raise ValueError('gripper_template_unavailable')
            scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
            _, best, _, (px, py) = cv2.minMaxLoc(scores)
            scores[max(0,py-10):min(scores.shape[0],py+11),
                   max(0,px-10):min(scores.shape[1],px+11)] = -1
            _, second, _, _ = cv2.minMaxLoc(scores)
            dx, dy = left+px+12-x, top+py+12-y
            if (not np.isfinite(best) or best < .75 or best-second < .05 or
                    abs(dx)>20 or abs(dy-expected_delta)>15):
                raise ValueError('gripper_template_unavailable')
            deltas.append((dx, dy))
            strengths.append(best)
        if (len(deltas) != 2 or max(strengths) < .84 or
                any(abs(deltas[0][i]-deltas[1][i]) > 3 for i in (0, 1))):
            raise ValueError('gripper_template_unavailable')
        return (int(round(band_x + sum(d[0] for d in deltas)/2.0)),
                int(round(band_y + sum(d[1] for d in deltas)/2.0)))

    def _band_template_position(self, frame, tracker, expected_y=None):
        x, y, template = tracker['band_template']
        left, right = max(0, x-55), min(frame.shape[1], x+55)
        if expected_y is None:
            top, bottom = max(0, y-45), min(frame.shape[0], y+155)
        else:
            top = max(0, int(round(expected_y))-35)
            bottom = min(frame.shape[0], int(round(expected_y))+35)
        search = cv2.cvtColor(frame[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
        scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
        _, best, _, (px, py) = cv2.minMaxLoc(scores)
        scores[max(0,py-20):min(scores.shape[0],py+21),
               max(0,px-20):min(scores.shape[1],px+21)] = -1
        _, second, _, _ = cv2.minMaxLoc(scores)
        center = (left+px+20, top+py+20)
        if (not np.isfinite(best) or best < .75 or best-second < .1 or
                abs(center[0]-x) > 20 or
                (expected_y is not None and abs(center[1]-expected_y) > 15)):
            raise ValueError('gripper_template_unavailable')
        return center

    def _approach_observation(self, frame, tracker, expected_band_y=None):
        points = []
        for x, y, patch in tracker['templates']:
            search = frame[y-30:y+30, x-30:x+30]
            scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
            _, best, _, (px, py) = cv2.minMaxLoc(scores)
            scores[max(0, py-8):min(scores.shape[0], py+9),
                   max(0, px-8):min(scores.shape[1], px+9)] = -1
            _, second, _, _ = cv2.minMaxLoc(scores)
            if not np.isfinite(best) or best < .8 or best-second < .04:
                raise ValueError('sticker_track_unavailable')
            points.append([x-30+px+15, y-30+py+15])
        band_x, band_y = self._pivot_template_position(frame, tracker, expected_band_y)
        box_x, _ = self._box_match(frame, tracker['box'])
        return {'cube_x': (points[0][0]+points[1][0])/2.0,
                'cube_y': (points[0][1]+points[1][1])/2.0,
                'band_x': band_x, 'band_y': band_y, 'box_x': box_x}

    def _approach_retry(self, sample, tracker, expected_band_y=None):
        for _ in range(6):
            if sample is None: break
            try:
                result = self._approach_observation(sample['frame'], tracker,
                                                    expected_band_y=expected_band_y)
                if self._sample_fresh(sample): return result
                raise ValueError('stale_approach_observation')
            except ValueError as exc:
                if str(exc) != 'gripper_template_unavailable': raise
            sample = self._next_sample()
        raise ValueError('gripper_template_unavailable')

    def _displacement(self, before, after, tracker):
        def box_xy(frame):
            anchor = tracker['box']
            search = cv2.cvtColor(frame[280:360, 0:550], cv2.COLOR_BGR2GRAY)
            template = cv2.cvtColor(anchor, cv2.COLOR_BGR2GRAY)
            scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
            _, best, _, (x, y) = cv2.minMaxLoc(scores)
            h, w = anchor.shape[:2]
            scores[max(0,y-h//2):min(scores.shape[0],y+h//2+1),
                   max(0,x-w//2):min(scores.shape[1],x+w//2+1)] = -1
            _, second, _, _ = cv2.minMaxLoc(scores)
            if not np.isfinite(best) or best < .9 or best-second < .1:
                raise ValueError('box_reference_unavailable')
            return x, y
        def marker_xy(frame, x, y, patch):
            if (patch.shape != (30, 30, 3) or x-15 < 0 or y-15 < 0 or
                    x+15 > frame.shape[1] or y+15 > frame.shape[0]):
                raise ValueError('sticker_track_near_edge')
            left, top = max(0, x-45), max(0, y-45)
            right, bottom = min(frame.shape[1], x+45), min(frame.shape[0], y+45)
            search=frame[top:bottom,left:right]
            scores=cv2.matchTemplate(search,patch,cv2.TM_CCOEFF_NORMED)
            _,best,_,(px,py)=cv2.minMaxLoc(scores)
            scores[max(0,py-8):min(scores.shape[0],py+9),
                   max(0,px-8):min(scores.shape[1],px+9)] = -1
            _,second,_,_=cv2.minMaxLoc(scores)
            if not np.isfinite(best) or best < .8 or best-second < .04:
                raise ValueError('sticker_track_unavailable')
            return left+px+15, top+py+15
        box0,box1=box_xy(before),box_xy(after)
        result=[]
        for x,y,patch in tracker['templates']:
            a=marker_xy(before,x,y,patch);b=marker_xy(after,x,y,patch)
            result.append([b[0]-a[0]-(box1[0]-box0[0]), b[1]-a[1]-(box1[1]-box0[1])])
        return result

    def _q2_step(self, target, row):
        return self._stepper(self.sdk, axis=2, target=target, bounds=(300,410), max_step=16,
                             camera_ok=None, observation_mode='onboard', onboard_frame=self._frame,
                             stop_event=self.stop, record=self.record, expected_axis_position=row['position'],
                             expected_axis_goal=row['goal'], inactive_tolerances={5:4})

    @staticmethod
    def _step_ok(result):
        return (isinstance(result,dict) and result.get('status') in ('stalled','target_observed') and
                result.get('motion_command_attempted') is True and
                result.get('hold') == 'goal read back; physical stop unverified' and
                type(result.get('last_position')) is int)

    def read_pose(self):
        return {str(i): (self._row(i)['position'] - 512) * 180.0 / 850.0 for i in (1, 5)}

    def move_pose(self, angles):
        actual = self.read_pose()
        if any(abs(float(angles[str(i)]) - actual[str(i)]) > 3 for i in (1, 5)):
            raise RuntimeError('unvalidated pose change')

    def run_stage(self, name, cmd, sample):
        """A shelf order must never use the bench routine's saved pickup pose."""
        try:
            if self.stop.is_set() or sample.get('cancelled', lambda: False)():
                return {'status': 'unknown', 'reason': 'stopped'}
            if not self.calibration or not callable(self.observe_target):
                return {'status': 'unknown', 'reason': 'calibration_required'}
            allowed = (OnboardCommandCycle.PLACE if cmd.get('op') == 'place'
                       else ('search_target',) + OnboardCommandCycle.PICK)
            if name not in allowed or not callable(self.shelf_stage):
                return {'status': 'unknown', 'reason': 'shelf_stage_unavailable'}
            observation = self.observe_target(sample)
            calibration = dict(self.calibration, sequence=sample['sequence'])
            if (not validate_target(cmd, observation, calibration, stage=name) or
                    not 0 <= self.clock() - sample['received_at'] <= .5):
                return {'status': 'unknown', 'reason': 'unconfirmed_target'}
            latest = sample.get('latest_frame')
            self._sequence = sample['sequence']
            def checked_frame():
                if self.stop.is_set() or sample.get('cancelled', lambda: False)():
                    return None
                newer = latest()
                if newer is None:
                    return None
                if newer['sequence'] <= self._sequence:
                    return None
                expected = dict(self.calibration, sequence=newer['sequence'])
                if (not validate_target(cmd, self.observe_target(newer), expected, stage=name) or
                        not 0 <= self.clock() - newer['received_at'] <= .5):
                    raise ValueError('target changed within stage')
                self._sequence = newer['sequence']
                return newer
            if self.stop.is_set() or sample.get('cancelled', lambda: False)():
                return {'status': 'unknown', 'reason': 'stopped'}
            return self.shelf_stage(name, dict(cmd), dict(sample, latest_frame=checked_frame))
        except Exception:
            return {'status': 'unknown', 'reason': 'observation_failed'}

    def _run_lab_stage(self, name, cmd, sample):
        def unknown(reason): return {'status': 'unknown', 'reason': reason}
        if self.stop.is_set() or not isinstance(sample, dict):
            return unknown('stopped_or_missing_sample')
        self._latest = sample.get('latest_frame')
        self._sequence = sample.get('sequence', -1)
        try:
            if name == 'search_target':
                cube = self._detector(sample['frame'])
                if not self._sample_fresh(sample):return unknown('stale_search_observation')
                if cube.get('status') == 'candidate':
                    return {'status':'observed','scope':'visible 2D cube'}
                hint = self._edge_detector(sample['frame'])
                if not self._sample_fresh(sample):return unknown('stale_search_observation')
                if hint.get('status') != 'candidate':return unknown('no_unambiguous_edge_hint')
                rows = self._stationary()
                if not (460 <= rows[4]['position'] <= 479 and 494 <= rows[1]['position'] <= 648 and
                        300 <= rows[2]['position'] <= 380 and 550 <= rows[3]['position'] <= 554 and
                        814 <= rows[5]['position'] <= 819):return unknown('unexpected_search_pose')
                raised = self._run_lab_stage('raise_clearance', cmd, sample)
                if raised.get('status') != 'observed':return unknown('search_clearance_unconfirmed')
                sample = self._next_sample()
                if sample is None:return unknown('frame_unavailable')
                cube = self._detector(sample['frame'])
                if not self._sample_fresh(sample):return unknown('stale_search_observation')
                if cube.get('status') == 'candidate':return {'status':'observed','scope':'visible 2D cube'}
                hint = self._edge_detector(sample['frame'])
                if not self._sample_fresh(sample):return unknown('stale_search_observation')
                if hint.get('status') != 'candidate':return unknown('edge_hint_lost')
                direction = hint['direction']; previous_x = hint['visible_x']
                start = self._stationary()[1]['position']
                for _ in range(6):
                    row = self._stationary()[1]; pos = row['position']; target = pos+direction*7
                    if not self._sample_fresh(sample):return unknown('stale_search_observation')
                    if not 494 <= target <= 648 or abs(target-start)>42:return unknown('search_limit')
                    result = self._stepper(self.sdk, axis=1, target=target, bounds=(494,648),
                                           max_step=8, camera_ok=None, observation_mode='onboard',
                                           onboard_frame=self._frame, stop_event=self.stop,
                                           record=self.record, expected_axis_position=pos,
                                           expected_axis_goal=row['goal'], inactive_tolerances={5:4})
                    if not self._step_ok(result):return unknown('search_step_unconfirmed')
                    after = self._wait_for_hold(1, result['hold_goal']); dq = after['position']-pos
                    if dq*direction<=0 or abs(after['position']-result['last_position'])>2:
                        return unknown('search_feedback_mismatch')
                    found = None
                    for _ in range(5):
                        sample = self._next_sample()
                        if sample is None:break
                        cube = self._detector(sample['frame'])
                        if not self._sample_fresh(sample):return unknown('stale_search_observation')
                        if cube.get('status') == 'candidate':
                            points = cube.get('sticker_centers_px')
                            if isinstance(points,list) and len(points)==2:
                                found = ('cube', min((p[0] for p in points),key=lambda x:abs(x-previous_x)))
                                break
                        hint = self._edge_detector(sample['frame'])
                        if not self._sample_fresh(sample):return unknown('stale_search_observation')
                        if hint.get('status') == 'candidate' and hint.get('direction') == direction:
                            found = ('hint', hint['visible_x']);break
                    if found is None:return unknown('search_visual_reference_lost')
                    dx=found[1]-previous_x
                    if dx*dq>=0 or abs(dx+2.93*dq)>max(12,abs(2.93*dq)*.8):
                        return unknown('search_visual_response_mismatch')
                    self.record({'kind':'search_feedback','joint_delta':dq,'marker_delta':dx,'time':self.clock()})
                    if found[0]=='cube':return {'status':'observed','scope':'visible 2D cube'}
                    previous_x=found[1]
                return unknown('search_step_limit')
            if name == 'verify_empty':
                rows = self._stationary()
                if not (460 <= rows[4]['position'] <= 479 and
                        494 <= rows[1]['position'] <= 648 and
                        300 <= rows[2]['position'] <= 410 and
                        550 <= rows[3]['position'] <= 554 and
                        814 <= rows[5]['position'] <= 819):
                    return unknown('unexpected_start_pose')
                sample, cube = self._sample_with_cube(sample)
                if sample is None: return unknown('cube_not_visible')
                rows = self._stationary(); grip = rows[4]
                if grip.get('speed') == 0:
                    if getattr(self.sdk, 'recovery_required', True) or self.sdk.verify_codec().get('ok') is not True:
                        return unknown('gripper_speed_sdk_unavailable')
                    if self.stop.is_set(): return unknown('stopped')
                    start = self.clock()
                    self.sdk.write_word(4, 46, 20, self.clock, start + .5)
                    if self.clock() > start + .5:return unknown('gripper_speed_write_timeout')
                    after = self._stationary()[4]
                    if (after.get('speed') != 20 or after.get('goal') != grip.get('goal') or
                            abs(after['position']-grip['position']) > 1):
                        return unknown('gripper_speed_readback_mismatch')
                    self.record({'kind':'gripper_speed_initialized','speed':20,'time':self.clock()})
                elif type(grip.get('speed')) is not int or not 1 <= grip['speed'] <= 30:
                    return unknown('gripper_speed_out_of_range')
                return {'status': 'observed', 'scope': 'open gripper and visible 2D cube'}
            if name == 'raise_clearance':
                for _ in range(9):
                    rows = self._stationary(); row = rows[2]; pos = row['position']
                    if 365 <= pos <= 380: return {'status': 'observed', 'position': pos}
                    if not 300 <= pos < 365: return unknown('q2_outside_clearance_region')
                    target = min(pos + 15, 380)
                    result = self._stepper(self.sdk, axis=2, target=target, bounds=(300, 410),
                                           max_step=16, camera_ok=None, observation_mode='onboard',
                                           onboard_frame=self._frame, stop_event=self.stop,
                                           record=self.record, expected_axis_position=pos,
                                           expected_axis_goal=row['goal'], inactive_tolerances={5: 4})
                    if (result.get('status') not in ('stalled', 'target_observed') or
                            result.get('motion_command_attempted') is not True or
                            result.get('hold') != 'goal read back; physical stop unverified'):
                        return unknown('q2_step_unconfirmed')
                    new = self._stationary()[2]
                    if (new['goal'] != result.get('hold_goal') or
                            abs(new['position']-result['last_position']) > 2 or
                            new['position'] <= pos + 1 or new['position'] > 380):
                        return unknown('q2_no_progress_or_overshoot')
                    if 365 <= new['position'] <= 380:
                        return {'status': 'observed', 'position': new['position']}
                return unknown('q2_step_limit')
            if name == 'find_target':
                sample, cube = self._sample_with_cube(sample)
                if sample is None:return unknown('target_or_gripper_marker_unavailable')
                band = self._marker(sample['frame'], RAISED_MARKER_ROI)
                if cube.get('status') != 'candidate' or band.get('status') != 'candidate':
                    return unknown('target_or_gripper_marker_unavailable')
                return {'status': 'observed', 'cube': cube, 'band': band}
            if name == 'align':
                sample, cube = self._sample_with_cube(sample)
                if sample is None: return unknown('cube_not_visible')
                points = cube.get('sticker_centers_px')
                if not isinstance(points, list) or len(points) != 2:
                    return unknown('cube_stickers_missing')
                anchor = self._make_box_bank(sample['frame'], points)
                before = self._stable_alignment(sample, anchor)
                for _ in range(30):
                    error = before['cube_x'] - (before['band_x'] - 99.8)
                    if abs(error) <= 8:
                        return {'status': 'observed', 'scope': '2D alignment only', 'error_px': error}
                    rows = self._stationary(); row = rows[1]; pos = row['position']
                    direction = -1 if error < 0 else 1
                    target = pos + direction * 7
                    if not 494 <= target <= 648: return unknown('q1_limit')
                    result = self._stepper(self.sdk, axis=1, target=target, bounds=(494, 648),
                                           max_step=8, camera_ok=None, observation_mode='onboard',
                                           onboard_frame=self._frame, stop_event=self.stop,
                                           record=self.record, expected_axis_position=pos,
                                           expected_axis_goal=row['goal'], inactive_tolerances={5: 4})
                    if (result.get('status') not in ('stalled', 'target_observed') or
                            result.get('motion_command_attempted') is not True or
                            result.get('hold') != 'goal read back; physical stop unverified'):
                        return unknown('q1_step_unconfirmed')
                    after_row = self._wait_for_hold(1, result['hold_goal'])
                    dq = after_row['position'] - pos
                    if (after_row['goal'] != result.get('hold_goal') or dq * direction <= 0 or
                            abs(after_row['position'] - result['last_position']) > 2):
                        return unknown('q1_feedback_mismatch')
                    after_sample = self._next_sample()
                    if after_sample is None:return unknown('frame_unavailable')
                    after_sample, cube = self._sample_with_cube(after_sample)
                    if after_sample is None:return unknown('cube_not_visible')
                    after = self._stable_alignment(after_sample, anchor)
                    dx = after['cube_x'] - before['cube_x']
                    bx = after['box_x'] - before['box_x']
                    new_error = after['cube_x'] - (after['band_x'] - 99.8)
                    self.record({'kind': 'alignment_feedback', 'before': before, 'after': after,
                                 'joint_delta': dq, 'cube_delta': dx, 'box_delta': bx,
                                 'error_before': error, 'error_after': new_error, 'time': self.clock()})
                    if (abs(after['band_x']-before['band_x']) > 10 or
                            abs(dx - 1.53*bx) > 8 or abs(dx + 2.93*dq) > max(10, abs(2.93*dq)*.7) or
                            (abs(new_error) > 8 and abs(new_error) >= abs(error)-2)):
                        return unknown('q1_visual_response_mismatch')
                    anchor = self._refresh_box_bank(after_sample['frame'], anchor, after['box_x'])
                    before = after
                return unknown('q1_step_limit')
            if name == 'approach':
                sample, cube = self._sample_with_cube(sample)
                if sample is None:return unknown('cube_not_visible')
                tracker = self._prepare_approach(sample['frame'])
                before = self._approach_retry(sample, tracker)
                for _ in range(12):
                    if abs((before['cube_x']-before['band_x'])+102.77) > 18:
                        return unknown('horizontal_mismatch')
                    # The first physical trial stopped short in depth. Use a
                    # slightly lower image target while keeping joint bounds.
                    error = before['band_y']-before['cube_y']+38.0
                    if abs(error) <= 5:
                        self.approach_position = self._stationary()[2]['position']
                        self._tracker = tracker
                        return {'status': 'observed', 'scope': '2D approach only', 'error_px': error}
                    if error > 20:return unknown('height_overshoot')
                    rows = self._stationary(); row = rows[2]; pos = row['position']
                    delta = (15 if error > 0 else
                             max(-11, min(-4, int(round(error/2.07)))))
                    target = min(410, max(300, pos+delta))
                    if target == pos:return unknown('q2_limit')
                    result = self._stepper(self.sdk, axis=2, target=target, bounds=(300, 410),
                                           max_step=16, camera_ok=None, observation_mode='onboard',
                                           onboard_frame=self._frame, stop_event=self.stop,
                                           record=self.record, expected_axis_position=pos,
                                           expected_axis_goal=row['goal'], inactive_tolerances={5: 4})
                    if (result.get('status') not in ('stalled', 'target_observed') or
                            result.get('motion_command_attempted') is not True or
                            result.get('hold') != 'goal read back; physical stop unverified'):
                        return unknown('q2_step_unconfirmed')
                    after_row = self._wait_for_hold(2, result['hold_goal']);dq = after_row['position']-pos
                    if (after_row['goal'] != result.get('hold_goal') or dq * delta <= 0 or
                            abs(after_row['position']-result['last_position']) > 2):
                        return unknown('q2_feedback_mismatch')
                    newer = self._next_sample()
                    if newer is None:return unknown('frame_unavailable')
                    after = self._approach_retry(newer, tracker,
                                                 expected_band_y=before['band_y']-2.07*dq)
                    dy = after['band_y']-before['band_y']
                    self.record({'kind': 'approach_feedback', 'before': before, 'after': after,
                                 'joint_delta': dq, 'band_delta_y': dy, 'time': self.clock()})
                    if (abs(after['cube_x']-before['cube_x']) > 8 or
                            abs(after['cube_y']-before['cube_y']) > 8 or
                            abs(after['box_x']-before['box_x']) > 5 or
                            abs(after['band_x']-before['band_x']) > 10 or abs(dy) <= 1 or dy*dq >= 0 or
                            abs(after['band_y']-after['cube_y']+38.0) > abs(error)+2 or
                            abs(dy-(-2.07*dq)) > max(12, abs(2.07*dq)*.8)):
                        return unknown('q2_visual_response_mismatch')
                    before = after
                return unknown('q2_step_limit')
            if name == 'close':
                if not hasattr(self, '_tracker') or not hasattr(self, 'approach_position'):
                    return unknown('approach_not_observed')
                rows = self._stationary()
                pose = {i: {'position': rows[i]['position'], 'goal': rows[i]['goal']} for i in (1,2,3,5)}
                initial = rows[4]['position']
                for _ in range(9):
                    rows=self._stationary();row=rows[4];pos=row['position']
                    if pos <= 425:break
                    if pos-16 < 400:return unknown('gripper_limit')
                    result=self._gripper(self.sdk,target=pos-16,expected_position=pos,
                                         expected_goal=row['goal'],expected_axes=pose,
                                         camera_ok=lambda:self._frame() is not None,stop_event=self.stop)
                    self.record({'kind':'gripper_step_result', 'expected_axes':pose,
                                 'initial_position':pos, 'result':result, 'time':self.clock()})
                    if not self._step_ok(result):return unknown('gripper_step_unconfirmed')
                    after=self._stationary()[4]
                    if (after['goal'] != result.get('hold_goal') or
                            abs(after['position']-result['last_position']) > 2 or after['position'] > pos+1):
                        return unknown('gripper_feedback_mismatch')
                    if after['position'] >= pos:break
                if self._stationary()[4]['position'] >= initial:
                    return unknown('gripper_no_initial_progress')
                closed_sample = self._next_sample()
                if closed_sample is None:return unknown('closed_frame_unavailable')
                self.pick_frame = closed_sample['frame'].copy()
                return {'status':'observed','scope':'gripper plateau, grasp not yet verified'}
            if name == 'lift':
                if not hasattr(self,'pick_frame') or not hasattr(self,'approach_position'):
                    return unknown('close_not_attempted')
                for _ in range(3):
                    row=self._stationary()[2];pos=row['position']
                    if pos-self.approach_position >= 10:return {'status':'observed','position':pos}
                    target=min(pos+15,410)
                    if target<=pos:return unknown('q2_limit')
                    result=self._q2_step(target,row)
                    if not self._step_ok(result):return unknown('lift_step_unconfirmed')
                    after=self._stationary()[2]
                    if (after['goal']!=result.get('hold_goal') or
                            abs(after['position']-result['last_position'])>2 or after['position']<=pos):
                        return unknown('lift_no_progress')
                    if after['position']-self.approach_position >= 10:
                        return {'status':'observed','position':after['position']}
                return unknown('lift_step_limit')
            if name in ('verify_lift','verify_held'):
                if not hasattr(self,'pick_frame') or not hasattr(self,'_tracker'):
                    return unknown('lift_reference_missing')
                shifts=self._displacement(self.pick_frame,sample['frame'],self._tracker)
                if not self._sample_fresh(sample):return unknown('stale_lift_observation')
                if (len(shifts)!=2 or any(len(p)!=2 or p[1]>-6 for p in shifts) or
                        abs(shifts[0][1]-shifts[1][1])>12):
                    return unknown('two_marker_lift_not_observed')
                return {'status':'observed','scope':'2D lift evidence','relative_px':shifts}
            if name == 'lower':
                if not hasattr(self,'approach_position'):return unknown('return_position_missing')
                for _ in range(3):
                    row=self._stationary()[2];pos=row['position']
                    if abs(pos-self.approach_position)<=3:return {'status':'observed','position':pos}
                    target=max(self.approach_position,pos-15)
                    if target>=pos:return unknown('invalid_return_position')
                    result=self._q2_step(target,row)
                    if not self._step_ok(result):return unknown('lower_step_unconfirmed')
                    after=self._stationary()[2]
                    if (after['goal']!=result.get('hold_goal') or
                            abs(after['position']-result['last_position'])>2 or after['position']>=pos):
                        return unknown('lower_no_progress')
                return unknown('lower_step_limit')
            if name == 'verify_support':
                shifts=self._displacement(self.pick_frame,sample['frame'],self._tracker)
                if not self._sample_fresh(sample):return unknown('stale_support_observation')
                if len(shifts)!=2 or any(len(p)!=2 or abs(p[0])>6 or abs(p[1])>5 for p in shifts):
                    return unknown('support_position_not_observed')
                self.return_frame=sample['frame'].copy()
                return {'status':'observed','scope':'2D return position','relative_px':shifts}
            if name == 'release':
                if not hasattr(self,'return_frame'):return unknown('support_not_observed')
                for _ in range(10):
                    rows=self._stationary();r=rows[4];pos=r['position']
                    if pos>=465:return {'status':'observed','position':pos}
                    axes={i:{'position':rows[i]['position'],'goal':rows[i]['goal']} for i in range(1,6)}
                    def capture():
                        frame=self._frame()
                        if frame is None:return {}
                        t=frame['received_at']
                        return {'front':{'jpeg':frame['jpeg'],'read_interval_s':(t,t),'sequence':frame['sequence']}}
                    result=self._release(self.sdk,self.stop,capture=capture,sink=self.record,
                        support_observed=True,expected_axes=axes,open_target=min(pos+15,480),
                        measured_grip_bounds=(410,480),max_open_step=16,exclusive_port_confirmed=True,
                        frame_max_age=2.5,phase_timeout=6,max_drive=300,explicit_start=True,
                        axis5_tolerance=4,axis5_observed_range=(814,819),observation_mode='onboard')
                    if result.get('status') not in ('plateau_observed','target_observed'):
                        return unknown('release_step_unconfirmed')
                    after=self._stationary()[4]
                    if after['position']<=pos:return unknown('release_no_progress')
                    if after['position']>=465:return {'status':'observed','position':after['position']}
                return unknown('release_step_limit')
            if name == 'retreat':
                if self._stationary()[4]['position']<460:return unknown('gripper_not_open')
                self.return_frame=sample['frame'].copy()
                row=self._stationary()[2];pos=row['position'];target=min(pos+15,410)
                result=self._q2_step(target,row)
                if not self._step_ok(result):return unknown('retreat_step_unconfirmed')
                after=self._stationary()[2]
                if (after['goal']!=result.get('hold_goal') or
                        abs(after['position']-result['last_position'])>2 or after['position']<=pos):
                    return unknown('retreat_no_progress')
                return {'status':'observed','position':after['position']}
            if name == 'verify_release':
                if not hasattr(self,'return_frame'):return unknown('return_reference_missing')
                shifts=self._displacement(self.return_frame,sample['frame'],self._tracker)
                if not self._sample_fresh(sample):return unknown('stale_release_observation')
                if len(shifts)!=2 or any(len(p)!=2 or abs(p[0])>5 or abs(p[1])>5 for p in shifts):
                    return unknown('cube_moved_during_retreat')
                return {'status':'observed','scope':'2D cube remains on box after open and retreat','relative_px':shifts}
            return unknown('stage_not_implemented')
        except Exception as exc:
            return unknown('{}: {}'.format(type(exc).__name__, exc))
