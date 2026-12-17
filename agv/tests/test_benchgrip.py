# -*- coding: utf-8 -*-
"""benchgrip(선반 없이 물체 하나 인식·집기) 테스트. 합성 영상과 가짜 서보만 쓴다."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from agv import arm as A  # noqa: E402
from agv.perception.camera import camera_to_body  # noqa: E402
from agv.perception.scene import Box, finish, render  # noqa: E402
from agv.perception.shelf import camera_from_config, load_config  # noqa: E402
from agv.tools import benchgrip as B  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
K = 850.0 / 180.0

# Waveshare SCSCtrl.TTLServo: xyInput(x, y)가 2·3번에 보내는 원시 위치(planeLinkageReverse + returnOffset)
WAVESHARE_RAW = [((130, 50), 434, 372), ((140, -50), 651, 400), ((160, 20), 558, 439),
                 ((210, 120), 703, 792), ((175, 0), 628, 484)]


class FakeTTL(object):
    """가짜 서보. 4번(그리퍼)은 grip_stop보다 더 닫히지 않는다(물체에 막힘)."""

    def __init__(self, grip_stop=-90.0):
        self.raw = dict((i, 512) for i in range(1, 6))
        self.grip_stop = grip_stop
        self.sent = []

    def servoAngleCtrl(self, sid, ang, direction, speed):
        self.sent.append(sid)
        if sid == 4 and ang < self.grip_stop:
            ang = self.grip_stop
        self.raw[sid] = 512 + int(K * ang * direction)

    def infoSingleGet(self, sid):
        return self.raw[sid]


class SlowTTL(object):
    """읽을 때마다 목표 쪽으로 조금씩만 가는 서보(큰 각도는 여러 번 읽어야 닿음)."""

    def __init__(self, start_deg, step_raw=20):
        self.raw = dict((i, 512 + int(K * start_deg.get(str(i), 0.0))) for i in range(1, 6))
        self.goal = dict(self.raw)
        self.step = step_raw

    def servoAngleCtrl(self, sid, ang, direction, speed):
        self.goal[sid] = 512 + int(K * ang * direction)

    def infoSingleGet(self, sid):
        d = self.goal[sid] - self.raw[sid]
        self.raw[sid] += max(-self.step, min(self.step, d))
        return self.raw[sid]


def render_box(out_dir, n=4, x=190.0, y=0.0, yaw=0.0, mid=30):
    """받침(높이 150mm, 앞 모서리에 물체) 위 40mm 박스. 앞면 가운데에 마커."""
    cfg = load_config()
    cam = camera_from_config(cfg)
    R, t = camera_to_body(cfg["robot_geom"], cfg["observe_pose"]["servo_angles"])
    rng = np.random.RandomState(1)
    stand = Box([x + 40.0, y, 75.0], 0.0, (120.0, 160.0, 150.0), 110.0)
    box = Box([x, y, 170.0], yaw, (40.0, 40.0, 40.0), 150.0, [(mid, 0.0, 0.0, 25.0)])
    rays = cam.pixel_rays()
    for i in range(n):
        img = finish(render(cam, R, t, [stand, box], rays=rays, wall_x=500.0), rng)
        cv2.imwrite(os.path.join(out_dir, "f_%02d.png" % i), img)
    return os.path.join(out_dir, "f_*.png")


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
        cfg = load_config()
        self.assertEqual(B.arm_plan([190, 0, 170], 0.0, cfg)["problems"], [])
        self.assertTrue(B.arm_plan([190, 0, 20], 0.0, cfg)["problems"])      # 바닥: 카메라 보호선 아래
        self.assertTrue(B.arm_plan([270, 0, 170], 0.0, cfg)["problems"])     # 너무 멂
        self.assertTrue(B.arm_plan([190, 0, 170], 30.0, cfg)["problems"])    # 비스듬함
        p = B.arm_plan([200, 30, 170], None, cfg)
        self.assertGreater(p["pan_deg"], 0)                                   # 왼쪽(+y)이면 몸체 회전각 +
        self.assertLess(p["servo1_deg"], 0)                                   # JETANK 1번 서보는 + 가 오른쪽


    def test_plan_zero_offset(self):
        cfg = load_config()
        cfg["robot_geom"]["s1_zero_deg"] = -4.0
        p = B.arm_plan([200.0, 0.0, 170.0], None, cfg)      # 정면 물체 -> 1번은 영점 각도로
        self.assertAlmostEqual(p["servo1_deg"], -4.0, places=6)

    def test_plan_side_offset(self):
        # 손가락 사이 가운데가 팔 선에서 옆으로 dy 벗어나 있어도, 1번을 더 돌려 그 가운데가 목표에 오게 한다
        import math
        cfg = load_config()
        s1x = cfg["robot_geom"]["s1_axis_x_mm"]
        for dy in (-25.0, 25.0):
            p = B.arm_plan([195.0, 10.0, 170.0], None, cfg, tcp_dy=dy)
            a = math.radians(p["pan_deg"])                                     # 몸체 회전각
            gx = s1x + p["X_mm"] * math.cos(a) - dy * math.sin(a)
            gy = p["X_mm"] * math.sin(a) + dy * math.cos(a)
            self.assertLess(math.hypot(gx - 195.0, gy - 10.0), 0.5, dy)


class TestBench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        with io.open(os.path.join(ROOT, "agv", "config", "explore.json"), encoding="utf-8") as f:
            c = json.load(f)
        c.setdefault("arm", {})["servo_angles"] = {"1": 0.0, "2": -40.0, "3": 30.0, "5": 20.0}
        self.cfg_path = os.path.join(self.tmp, "cfg.json")
        with io.open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(c, ensure_ascii=False))
        self._sleep = (A.time.sleep, B.time.sleep)
        A.time.sleep = B.time.sleep = lambda s: None

    def tearDown(self):
        A._backend = None
        A.time.sleep, B.time.sleep = self._sleep
        shutil.rmtree(self.tmp)

    def run_tool(self, args, imgs, fake=None):
        A._backend = fake
        out = os.path.join(self.tmp, "out")
        rc = B.main(args + ["--config", self.cfg_path, "--camera", "image:" + imgs, "--full",
                            "--frames", "4", "--out", out])
        with io.open(os.path.join(out, "report.json"), encoding="utf-8") as f:
            return rc, json.load(f)

    def test_look_position(self):
        imgs = render_box(self.tmp, x=200.0, y=30.0, yaw=10.0)
        rc, rep = self.run_tool(["look", "--no-arm"], imgs)
        self.assertEqual(rc, 0)
        c = rep["box"]["center_mm"]
        self.assertLess(abs(c[0] - 200.0), 4.0)
        self.assertLess(abs(c[1] - 30.0), 4.0)
        self.assertLess(abs(c[2] - 170.0), 4.0)              # 받침 150 + 잡을 높이 20
        self.assertLess(abs(rep["box"]["yaw_deg"] - 10.0), 3.0)
        self.assertEqual(rep["plan"]["problems"], [])

    def test_look_waits_for_camera_pose(self):
        # 주행 자세(5번 +20)에서 관측 자세(-25)까지 천천히 가는 서보: 다 간 뒤의 각도로 계산해야 한다
        imgs = render_box(self.tmp)
        rc, rep = self.run_tool(["look"], imgs, SlowTTL({"1": 0.0, "2": -40.0, "3": 30.0, "5": 20.0}))
        self.assertEqual(rc, 0)
        self.assertLess(abs(rep["before"]["angles"]["5"] - (-25.0)), 2.5)
        self.assertLess(abs(rep["box"]["center_mm"][2] - 170.0), 6.0)
        self.assertLess(abs(rep["box"]["tilt_deg"]), 5.0)

    def test_grip_without_enable_does_not_move_arm(self):
        imgs = render_box(self.tmp)
        fake = FakeTTL(grip_stop=-40.0)
        rc, rep = self.run_tool(["grip"], imgs, fake)
        self.assertNotIn(4, fake.sent)                                        # 그리퍼 안 건드림
        self.assertEqual(fake.raw[2], 512 + int(K * -40.0))                   # 2·3번은 저장한 주행 자세 그대로
        self.assertEqual(fake.raw[3], 512 + int(K * 30.0))
        self.assertEqual(rep["result"], {"dry_run": True})
        self.assertEqual(rc, 0)

    def test_grip_holds_object(self):
        imgs = render_box(self.tmp)
        fake = FakeTTL(grip_stop=-40.0)
        rc, rep = self.run_tool(["grip", "--enable-arm", "--yes"], imgs, fake)
        r = rep["result"]
        self.assertFalse(r["missed"])
        self.assertFalse(r["slipped"])
        self.assertEqual(r["after_view"], "still_there")    # 사진 재생이라 물체가 그대로 보임 -> 실패로 판정
        self.assertFalse(r["ok"])
        self.assertEqual(fake.raw[4], 512)                   # 내려놓고 그리퍼 열림
        self.assertEqual(fake.raw[2], 512 + int(K * -40.0))  # 주행 자세로 돌아옴

    def test_grip_missed(self):
        imgs = render_box(self.tmp)
        rc, rep = self.run_tool(["grip", "--enable-arm", "--yes", "--no-place"], imgs, FakeTTL(grip_stop=-90.0))
        self.assertTrue(rep["result"]["missed"])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
