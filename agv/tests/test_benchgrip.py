# -*- coding: utf-8 -*-
"""Non-actuating physical-2 bench checks using synthetic frames and memory only."""
import io
import json
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from agv.perception.shelf import ShelfLayout, load_config
from agv.tools import benchgrip as B

K = 850.0 / 180.0

# Waveshare SCSCtrl.TTLServo: xyInput(x, y)가 2·3번에 보내는 원시 위치(planeLinkageReverse + returnOffset)
WAVESHARE_RAW = [((130, 50), 434, 372), ((140, -50), 651, 400), ((160, 20), 558, 439),
                 ((210, 120), 703, 792), ((175, 0), 628, 484)]


class TestIK(unittest.TestCase):
    def test_matches_waveshare(self):
        for (x, y), r2, r3 in WAVESHARE_RAW:
            ang = B.ik(x, y)
            self.assertEqual(512 + int(K * ang["2"]), r2, (x, y))
            self.assertEqual(512 + int(K * ang["3"]), r3, (x, y))

    def test_out_of_reach(self):
        self.assertIsNone(B.ik(300, 0))
        self.assertIsNone(B.ik(-10, 50))

    def test_plan_limits(self):
        cfg = B.bench_config()[0]
        self.assertEqual(B.arm_plan([190, 0, 170], 0.0, cfg)["problems"], [])
        self.assertTrue(B.arm_plan([190, 0, 20], 0.0, cfg)["problems"])      # 바닥: 카메라 보호선 아래
        self.assertTrue(B.arm_plan([270, 0, 170], 0.0, cfg)["problems"])     # 너무 멂
        self.assertTrue(B.arm_plan([190, 0, 170], 30.0, cfg)["problems"])    # 비스듬함
        p = B.arm_plan([200, 30, 170], None, cfg)
        self.assertGreater(p["pan_deg"], 0)                                   # 왼쪽(+y)이면 몸체 회전각 +
        self.assertLess(p["servo1_deg"], 0)                                   # JETANK 1번 서보는 + 가 오른쪽


    def test_plan_zero_offset(self):
        cfg = B.bench_config()[0]
        cfg["robot_geom"]["s1_zero_deg"] = -4.0
        p = B.arm_plan([200.0, 0.0, 170.0], None, cfg)      # 정면 물체 -> 1번은 영점 각도로
        self.assertAlmostEqual(p["servo1_deg"], -4.0, places=6)

    def test_plan_side_offset(self):
        # 손가락 사이 가운데가 팔 선에서 옆으로 dy 벗어나 있어도, 1번을 더 돌려 그 가운데가 목표에 오게 한다
        import math
        cfg = B.bench_config()[0]
        s1x = cfg["robot_geom"]["s1_axis_x_mm"]
        for dy in (-25.0, 25.0):
            p = B.arm_plan([195.0, 10.0, 170.0], None, cfg, tcp_dy=dy)
            a = math.radians(p["pan_deg"])                                     # 몸체 회전각
            gx = s1x + p["X_mm"] * math.cos(a) - dy * math.sin(a)
            gy = p["X_mm"] * math.sin(a) + dy * math.cos(a)
            self.assertLess(math.hypot(gx - 195.0, gy - 10.0), 0.5, dy)


class TestBench(unittest.TestCase):
    def setUp(self):
        self.cfg, self.cam, self.drive = B.bench_config()

    def test_separate_profile_never_overrides_active_calibration(self):
        self.assertEqual(self.cam.model, 'pinhole')
        self.assertEqual(self.cam.size, (1280, 720))
        self.assertEqual(self.drive['5'], 37.9)
        self.assertEqual(self.cfg['robot_geom']['camera_z_mm'], 140)
        self.assertEqual(self.cfg['robot_geom']['camera_x_from_s1_mm'], 60)
        self.assertEqual(self.cfg['robot_geom']['tilt_offset_deg'], -4)
        self.assertEqual(self.cfg['arm']['tcp_offset_mm'], [0, 10, 0])
        self.assertNotIn('s1_servo_sign', load_config()['robot_geom'])
        self.assertNotEqual(self.cfg['arm']['gripper_open_deg'], load_config()['arm']['gripper_open_deg'])
        self.assertNotIn('robots', B.PROFILE.parts[-2:])

    def test_camera_and_arm_pan_agree(self):
        geom = self.cfg['robot_geom']
        _, origin = B.bench_transform(geom, {'1': -30., '5': -25.})
        self.assertAlmostEqual(origin[1], 30., places=6)
        self.assertAlmostEqual(origin[2], 140., places=6)

    def test_default_grip_never_opens_hardware(self):
        with patch('agv.arm._ttl', side_effect=AssertionError('servo')), \
                patch.object(cv2, 'VideoCapture', side_effect=AssertionError('camera')), \
                patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(B.main([]), 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report['dry_run'])
        self.assertFalse(report['physical_grip_verified'])
        self.assertEqual(report['hardware_commands'], 0)
        self.assertEqual(report['source'], 'synthetic')
        self.assertEqual(report['robot'], 'physical-2')
        self.assertEqual(report['plan']['problems'], [])
        self.assertAlmostEqual(report['box']['bottom_z_mm'], 146., delta=3.)
        self.assertAlmostEqual(report['plan']['Y_mm'], 6., delta=3.)
        names = [step['stage'] for step in report['stages']]
        self.assertLess(names.index('lift'), names.index('release'))
        self.assertEqual(report['stages'][0]['degrees']['4'], 30.)

    def test_limited_to_inert_inputs(self):
        for args in (['--robot', 'physical-1'], ['--enable-arm'], ['--camera', 'gst'], ['--yes']):
            with self.assertRaises(SystemExit), patch('sys.stderr', io.StringIO()):
                B.main(args)

    def test_replay_saved_image_and_reject_wrong_marker(self):
        layout = ShelfLayout(self.cfg)
        rot, trans = B.bench_transform(self.cfg['robot_geom'], self.cfg['observe_pose']['servo_angles'])
        frame = next(B.synthetic_frames(self.cam, layout, rot, trans, 31))
        data = cv2.imencode('.png', frame)[1]
        with patch.object(B.glob, 'glob', return_value=['frame.png']), \
                patch.object(B.Path, 'is_file', return_value=True), \
                patch.object(np, 'fromfile', return_value=data), \
                patch('sys.stdout', new_callable=io.StringIO) as out, patch('sys.stderr', io.StringIO()):
            self.assertEqual(B.main(['look', '--camera', 'image:frame.png', '--id', '31']), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(report['stages'], [])
            self.assertEqual(report['box']['id'], 31)
            self.assertEqual(B.main(['grip', '--camera', 'image:frame.png', '--id', '30']), 1)

    def test_out_of_range_does_not_produce_stages(self):
        plan = B.arm_plan([300., 0., 170.], None, self.cfg)
        self.assertEqual(B.stages('grip', self.cfg, plan), [])
        plan = B.arm_plan([190., 0., 170.], None, self.cfg)
        with self.assertRaises(ValueError):
            B.stages('grip', self.cfg, plan)


if __name__ == '__main__':
    unittest.main()
