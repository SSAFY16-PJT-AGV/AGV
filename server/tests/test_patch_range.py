"""Display-only ranging for a fixed J05 to N06 approach. No robot or broker."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dotenv import dotenv_values

from server.tools import jetson_patch, session_ssh
from server.tools.jetson_patch import decode
from server.tools.jetson_reader import patch_outline
from server.tools.patch_range import RangeSession

try:
    import numpy as np
    from server.tools.patch_projection import FloorProjection
except ImportError:
    FloorProjection = None


PROFILE = dict(view='AGV_01:J05->N06', tilt_deg=24.8, chassis_offset_mm=[300, -40],
               patch_mm=[156, 156], corners_per_mille=[[487,467],[822,533],[836,978],[304,833]])
OBSERVED = [[821,531],[840,619],[850,753],[840,941],[815,975],[759,979],[539,937],
            [467,912],[304,833],[486,469],[730,506]]


class CalibrationRegistrationTests(unittest.TestCase):
    settings = {'JETSON_01_SSH_TARGET': 'unit@jetson.invalid', 'AGV_JETSON_01': 'tank-one',
                'AGV_RANGE_CALIBRATION_TARGET': 'unit@jetson.invalid',
                'AGV_RANGE_CALIBRATION_ROBOT': 'tank-one', 'AGV_LOOP_FORWARD': '1'}

    def test_calibration_matches_only_the_registered_target_and_robot(self):
        self.assertTrue(session_ssh.range_calibration_matches(self.settings))
        default_robot = dict(self.settings, AGV_RANGE_CALIBRATION_ROBOT='physical-1')
        del default_robot['AGV_JETSON_01']
        self.assertTrue(session_ssh.range_calibration_matches(default_robot))
        self.assertFalse(session_ssh.range_calibration_matches({'JETSON_01_SSH_TARGET': 'unit@jetson.invalid'}))
        for key, value in (('JETSON_01_SSH_TARGET', 'unit@other.invalid'),
                           ('AGV_JETSON_01', 'tank-two'),
                           ('AGV_RANGE_CALIBRATION_TARGET', ''),
                           ('AGV_RANGE_CALIBRATION_ROBOT', '')):
            with self.subTest(key=key), patch.object(jetson_patch, 'dotenv_values',
                                                   return_value=dict(self.settings, **{key: value})), \
                    patch.object(jetson_patch.mqtt, 'Client') as mqtt, \
                    patch.object(jetson_patch.subprocess, 'Popen') as ssh:
                self.assertFalse(session_ssh.range_calibration_matches(dict(self.settings, **{key: value})))
                with self.assertRaises(SystemExit):
                    jetson_patch.main(['--slot', '01', '--loop-forward'])
                mqtt.assert_not_called()
                ssh.assert_not_called()

    def test_same_address_registration_invalidates_stale_calibration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = root / '.env.pi'
            settings.write_text(''.join('%s=%s\n' % item for item in self.settings.items()))
            key = root / 'test-key'
            key.touch()
            key.with_suffix('.pub').write_text('ssh-ed25519 ' + 'A' * 68 + ' test\n')
            with patch.object(session_ssh, 'SETTINGS', settings), \
                    patch.object(session_ssh, 'KEY', key), \
                    patch.object(session_ssh, 'validate_targets'), \
                    patch.object(session_ssh, 'git_bin', return_value=root), \
                    patch.object(session_ssh.subprocess, 'run', return_value=Mock(returncode=1)), \
                    patch('builtins.input', side_effect=['', '', '등록']), patch('builtins.print'):
                session_ssh.setup()
            actual = dotenv_values(settings, interpolate=False)
            self.assertEqual(actual['JETSON_01_SSH_TARGET'], self.settings['JETSON_01_SSH_TARGET'])
            self.assertEqual(actual['AGV_JETSON_01'], self.settings['AGV_JETSON_01'])
            self.assertEqual(actual['AGV_LOOP_FORWARD'], '0')
            self.assertEqual(actual['AGV_RANGE_CALIBRATION_TARGET'], '')
            self.assertEqual(actual['AGV_RANGE_CALIBRATION_ROBOT'], '')
            self.assertFalse(session_ssh.range_calibration_matches(actual))


@unittest.skipIf(FloorProjection is None, 'optional desktop OpenCV dependencies')
class RangeTests(unittest.TestCase):
    def test_chassis_on_skewed_purple_from_orange(self):
        contour = [[871,1000],[122,1000],[132,958],[345,569],[734,582]]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'cal.json'
            profile.write_text(json.dumps(PROFILE))
            session = RangeSession(root / 'reading.json', profile, loop_forward=True)
            session.tilt = 24.8
            frame = json.dumps(dict(color='purple', line=True, outline=contour)).encode()
            with patch('builtins.print'):
                for stamp in (1, 1.2, 1.4):
                    result = decode(frame, stamp, session)
            self.assertEqual((result['approach_mm'], result['lateral_mm'], result['heading_deg']),
                             (259, -7, 0))
            self.assertNotIn('outline', result)
            self.assertIsNone(decode(frame.replace(b'purple', b'green'), 1.6, session)['approach_mm'])
            reference = root / 'n04.json'
            reference.write_text(json.dumps(dict(view='AGV_01:N01->N04', tilt_deg=24.8,
                                                 projected_mm=259, chassis_to_crossing_mm=[100,150])))
            session.reference = reference
            with patch('builtins.print'):
                for stamp in (2, 2.2, 2.4):
                    result = decode(frame, stamp, session)
            self.assertEqual((result['approach_mm'], result['lateral_mm']), (125, -7))
            self.assertEqual(session._correct_purple(279), 145)
            self.assertIsNone(session._correct_purple(380))
            self.assertIsNone(decode(b'{"color":"purple","line":true,"outline":[]}', 2.6, session)['approach_mm'])
            for stamp in (3, 3.2, 3.4):
                result = decode(frame.replace(b'purple', b'green'), stamp, session)
            self.assertEqual(result['approach_mm'], 259)

    def test_measured_contour_and_independent_shifted_shapes(self):
        m = FloorProjection(PROFILE, 24.8)
        self.assertEqual(m.measure(OBSERVED), (300, -40))
        self.assertEqual(m.measure([[501,440],[819,503],[838,904],[331,777]]), (318,-40))
        self.assertEqual(m.measure([[508,471],[840,537],[864,975],[331,850]]), (300,-30))
        # A near corner clips on the bottom, but both far corners stay visible.
        self.assertEqual(m.measure([[470,500],[825,570],[831,1000],[625,1000],[272,898]]),
                         (280,-40))

    def test_incompatible_camera_and_incomplete_patch(self):
        for tilt in (None, 37.9, float('nan')):
            with self.assertRaises(ValueError):
                FloorProjection(PROFILE, tilt)
        m = FloorProjection(PROFILE, 24.8)
        for raw in ([], [[40,40],[100,200],[100,150]],
                    [[486,469],[821,531],[812,610],[420,550]],
                    [[430,469],[995,531],[911,980],[302,834]],
                    [[430,40],[800,200],[900,950],[300,850]]):
            self.assertIsNone(m.measure(raw))

    def test_yellow_split_by_black_lines(self):
        bgr = np.zeros((240,320,3), dtype='uint8')
        bgr[110:220,90:270] = [0,255,255]
        bgr[:,160:177] = 0
        bgr[170:180] = 0
        cfg = dict(patch=dict(colors=dict(yellow=[(20,40)]), s_min=90, v_min=50))
        pts = patch_outline(bgr, 'yellow', cfg)
        self.assertEqual(len(pts), 4)
        self.assertEqual(set(tuple(p) for p in pts), {(282,460),(843,460),(282,916),(843,916)})

    def test_only_filtered_offsets_leave_pc_and_loss_invalidates(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'cal.json'
            measure = RangeSession(root / 'latest.json', profile)
            measure.tilt = 24.8
            msg = json.dumps(dict(color='yellow', line=True, outline=OBSERVED)).encode()
            self.assertIsNone(decode(msg, 1, measure)['approach_mm'])
            profile.write_text(json.dumps(PROFILE))
            with patch('builtins.print'):
                self.assertIsNone(decode(msg, 2, measure)['approach_mm'])
                self.assertIsNone(decode(msg, 2.1, measure)['approach_mm'])
                data = decode(msg, 2.2, measure)
            self.assertNotIn('outline', data)
            self.assertEqual((data['approach_mm'],data['lateral_mm']), (300,-40))
            self.assertIsNone(decode(msg, 4, measure)['approach_mm'])
            self.assertIsNone(decode(msg, 4.1, measure)['approach_mm'])
            other = decode(b'{"color":"blue","line":true}', 4.2, measure)
            self.assertNotIn('approach_mm', other)
            self.assertIsNone(decode(msg, 4.3, measure)['approach_mm'])
            self.assertIsNone(decode(b'{"color":"yellow","line":true}', 4.4, measure)['approach_mm'])
            with self.assertRaises(ValueError):
                decode(msg, 5)
            for bad in (None, [[0,1001]], [[0,False]], [[10,20]]*33):
                with self.assertRaises(ValueError):
                    decode(json.dumps(dict(color='yellow', line=True, outline=bad)).encode(), 6, measure)
