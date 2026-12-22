# -*- coding: utf-8 -*-
"""카메라 자세(팔 서보) 저장·적용 테스트. 실제 서보 대신 가짜 TTLServo를 쓴다."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from agv import arm as A  # noqa: E402


class FakeTTL(object):
    """Waveshare SCSCtrl.TTLServo 흉내: 원시 위치 0~1023(가운데 512), 850 = 180도."""

    def __init__(self, stuck=()):
        self.raw = {1: 512, 2: 600, 3: 400, 4: 512, 5: 630}
        self.torque = {}
        self.stuck = set(stuck)
        fake = self

        class PH(object):
            def write1ByteTxRx(self, port, sid, addr, val):
                assert addr == A.ADDR_TORQUE
                fake.torque[sid] = val
                return 0, 0
        self.packetHandler = PH()
        self.portHandler = object()

    def servoAngleCtrl(self, sid, ang, direction, speed):
        if sid not in self.stuck:
            self.raw[sid] = 512 + int((850.0 / 180) * ang * direction)

    def infoSingleGet(self, sid):
        return self.raw[sid]


class TestArm(unittest.TestCase):
    def setUp(self):
        self.fake = FakeTTL()
        A._backend = self.fake
        self.tmp = tempfile.mkdtemp()
        self.cfg_path = os.path.join(self.tmp, "explore.json")
        with io.open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"robot": {"id": "x"}, "arm": {"servo_angles": None}}))

    def tearDown(self):
        A._backend = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cfg(self):
        from agv.explore import load_config
        return load_config(self.cfg_path)

    def test_read_move_roundtrip(self):
        A.move({"5": 25.0, "2": -10.0}, settle_s=0)
        p = A.read_pose()
        self.assertAlmostEqual(p["5"], 25.0, delta=0.3)
        self.assertAlmostEqual(p["2"], -10.0, delta=0.3)
        self.assertEqual(sorted(p), ["1", "2", "3", "5"])      # 4번(집게)은 카메라와 무관

    def test_unsaved_pose_leaves_arm_alone(self):
        before = dict(self.fake.raw)
        r = A.apply_saved(self._cfg(), say=lambda *a: None, settle_s=0)
        self.assertFalse(r["ok"])
        self.assertIn("camtool arm", r["msg"])
        self.assertEqual(self.fake.raw, before)

    def test_save_then_apply(self):
        A.move({"5": 30.0}, settle_s=0)
        bak, old = A.save_pose(self.cfg_path, A.read_pose())
        self.assertTrue(os.path.exists(bak))
        self.assertIsNone(old)
        cfg = self._cfg()
        self.assertEqual(cfg["robot"]["id"], "x")                # 다른 설정은 그대로
        self.assertAlmostEqual(A.saved_pose(cfg)["5"], 30.0, delta=0.3)
        A.move({"5": -20.0, "1": 15.0}, settle_s=0)              # 누가 팔을 움직임
        r = A.apply_saved(cfg, say=lambda *a: None, settle_s=0)
        self.assertTrue(r["ok"], r)
        self.assertAlmostEqual(A.read_pose()["5"], 30.0, delta=0.3)
        self.assertAlmostEqual(A.read_pose()["1"], 0.0, delta=0.3)

    def test_stuck_servo_warns(self):
        A.save_pose(self.cfg_path, {"1": 0.0, "2": 20.0, "3": 0.0, "5": 30.0})
        self.fake.raw[2] = 512          # 0도에 걸려서 20도로 못 감
        self.fake.stuck.add(2)
        r = A.apply_saved(self._cfg(), say=lambda *a: None, settle_s=0)
        self.assertFalse(r["ok"])
        self.assertGreater(r["diff"], A.POSE_TOL_DEG)

    def test_calib_pose_warning(self):
        A.save_pose(self.cfg_path, {"1": 0.0, "2": 20.0, "3": 0.0, "5": 30.0})
        cfg = self._cfg()
        self.assertIsNone(A.calib_pose_warning(cfg, {"1": 0, "2": 20, "3": 0, "5": 31}, u"렌즈 보정값"))
        self.assertIn(u"다시 찍어야", A.calib_pose_warning(cfg, {"5": 40}, u"렌즈 보정값"))

    def test_camtool_arm_keys_and_save(self):
        """camtool arm: 5번을 골라 2도씩 세 번 올리고 p로 저장, q로 끝(카메라 없이)."""
        from agv.tools import camtool
        start = A.read_pose()["5"]
        with patch.object(camtool, "_Keys", return_value=ScriptedKeys("5+++pq")):
            rc = camtool.main(["--config", self.cfg_path, "arm", "--camera", "none", "--out", self.tmp])
        self.assertEqual(rc, 0)
        saved = A.saved_pose(self._cfg())
        self.assertAlmostEqual(saved["5"], start + 6.0, delta=0.5)
        self.assertEqual(sorted(saved), ["1", "2", "3", "5"])

    def test_free_mode_holds_where_moved_by_hand(self):
        from agv.tools import camtool
        # 힘을 뺀 뒤(첫 f) 손으로 5번을 움직였다고 치고 f -> p -> q
        orig_torque = A.torque

        def torque(on, ids=A.ARM_IDS):
            orig_torque(on, ids)
            if not on:
                self.fake.raw[5] = 512 + int(850.0 / 180 * 42)
        with patch.object(A, "torque", side_effect=torque), \
                patch.object(camtool, "_Keys", return_value=ScriptedKeys("ffpq")):
            rc = camtool.main(["--config", self.cfg_path, "arm", "--camera", "none", "--keep", "--out", self.tmp])
        self.assertEqual(rc, 0)
        self.assertEqual(self.fake.torque.get(5), 1)              # 끝나면 힘이 다시 켜져 있음
        self.assertAlmostEqual(A.saved_pose(self._cfg())["5"], 42.0, delta=0.5)


class ScriptedKeys(object):
    """Feed key actions without depending on Linux terminal or pipe polling."""

    def __init__(self, keys):
        self.keys = iter(keys)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def get(self, timeout):
        return next(self.keys, "q")


class FakeBus(object):
    """PCA9685 흉내: 0x60에만 응답, 레지스터 값을 기억."""

    def __init__(self, addr=0x60):
        self.addr = addr
        self.reg = {}

    def read_byte_data(self, addr, reg):
        if addr != self.addr:
            raise IOError("no device")
        return self.reg.get(reg, 0x11)

    def write_byte_data(self, addr, reg, val):
        assert addr == self.addr
        self.reg[reg] = val

    def pwm(self, ch):
        b = 0x06 + 4 * ch
        r = self.reg
        return (r.get(b, 0) | r.get(b + 1, 0) << 8, r.get(b + 2, 0) | r.get(b + 3, 0) << 8)


class TestPCA9685Motors(unittest.TestCase):
    """jetbot 라이브러리 없이 모터 보드를 움직이는 드라이버(Waveshare jetbot 포크와 같은 레지스터)."""

    def test_finds_board_and_sets_frequency(self):
        from agv.motordrv import PCA9685Motors
        bus = FakeBus(0x60)
        m = PCA9685Motors(smbus=bus)
        self.assertEqual(m.addr, 0x60)
        self.assertEqual(bus.reg[0xFE], 3)                        # 1600Hz 프리스케일

    def test_forward_and_reverse_pins(self):
        from agv.motordrv import PCA9685Motors
        bus = FakeBus(0x60)
        m = PCA9685Motors(smbus=bus)
        m.set_motors(0.5, -0.5)
        s = int(255 * 0.5) * 16
        self.assertEqual(bus.pwm(8), (0, s))                      # 왼쪽 속도(Adafruit 핀)
        self.assertEqual((bus.pwm(1), bus.pwm(0)), ((0, s), (0, 0)))   # 왼쪽 +: Waveshare ina에 PWM
        self.assertEqual((bus.pwm(2), bus.pwm(3)), ((0, 0), (0, s)))   # 오른쪽 -: inb에 PWM
        m.stop()
        self.assertEqual([bus.pwm(c) for c in (0, 1, 2, 3, 8, 13)], [(0, 0)] * 6)
        self.assertEqual([bus.pwm(c) for c in (9, 10, 11, 12)], [(0, 4096)] * 4)  # full-off direction pins

    def test_no_board(self):
        from agv.motordrv import PCA9685Motors
        with self.assertRaises(RuntimeError):
            PCA9685Motors(smbus=FakeBus(0x70))

    def test_wrapper_falls_back_without_jetbot(self):
        import agv.motordrv as md
        from agv.hw import JetbotMotors
        with patch.dict(sys.modules, {"jetbot": None}), patch.object(md, "open_bus", return_value=FakeBus(0x60)):
            jm = JetbotMotors(invert_left=True, trim=0.0)
        self.assertEqual(jm.driver, "pca9685@0x60")
        jm.set(0.3, 0.3)                                          # 왼쪽 반대(invert_left)
        self.assertEqual(jm.robot.bus.pwm(0)[1], int(255 * 0.3) * 16)

    def test_zero_hold_with_trim_stops_every_pca9685_output(self):
        import agv.motordrv as md
        from agv.hw import JetbotMotors
        bus = FakeBus(0x60)
        with patch.object(md, "open_bus", return_value=bus):
            motors = JetbotMotors(driver="pca9685", invert_left=True, trim=0.1)
        motors.set(0.3, 0.3)
        self.assertGreater(bus.pwm(0)[1], 0)
        self.assertGreater(bus.pwm(2)[1], 0)
        motors.set(0.0, 0.0)
        self.assertEqual([bus.pwm(c) for c in (0, 1, 2, 3, 8, 13)], [(0, 0)] * 6)
        self.assertEqual([bus.pwm(c) for c in (9, 10, 11, 12)], [(0, 4096)] * 4)


class FakeRobot(object):
    def __init__(self):
        self.commands = []
        self.stops = 0

    def set_motors(self, left, right):
        self.commands.append((left, right))

    def stop(self):
        self.stops += 1


class TestJetbotMotorSafety(unittest.TestCase):
    def test_zero_hold_bypasses_trim_and_preserves_nonzero_commands(self):
        from agv.hw import JetbotMotors
        robot = FakeRobot()
        with patch.dict(sys.modules, {"jetbot": SimpleNamespace(Robot=lambda: robot)}):
            motors = JetbotMotors(driver="jetbot", invert_left=True, invert_right=True, trim=0.1)
        motors.set(0.3, -0.25)
        self.assertAlmostEqual(robot.commands[0][0], -0.4)
        self.assertAlmostEqual(robot.commands[0][1], 0.35)
        motors.set(0.0, 0.0)
        self.assertEqual(robot.stops, 1)
        self.assertEqual(len(robot.commands), 1)
        motors.set(0.3, 0.0)
        self.assertAlmostEqual(robot.commands[1][0], -0.4)
        self.assertAlmostEqual(robot.commands[1][1], 0.1)

    def test_serve_wait_and_camera_failure_stop_without_trim(self):
        import numpy as np
        from agv import explore
        from agv.hw import JetbotMotors
        from agv.link import FakeLink, LinkController

        robot = FakeRobot()
        with patch.dict(sys.modules, {"jetbot": SimpleNamespace(Robot=lambda: robot)}):
            motors = JetbotMotors(driver="jetbot", trim=0.1)
        frames = iter([np.full((240, 320, 3), 255, dtype=np.uint8), None])
        camera = SimpleNamespace(read=lambda: next(frames), close=lambda: None)
        link = FakeLink("physical-test-camera-loss")

        def start_link(args, cfg, nav, nmap, runner, logger, controller=None):
            self.assertIsNone(controller)
            ctl = LinkController(link, nav, nmap.raw, start_node=args.start)
            ctl.attach(runner)
            return ctl, link

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        with tempfile.TemporaryDirectory() as out, patch.object(explore, "open_camera", return_value=camera), \
                patch.object(explore, "make_motors", return_value=motors), \
                patch.object(explore, "_start_link", side_effect=start_link):
            explore.main(["--mode", "serve", "--map", os.path.join(root, "maps", "mat_ssafy_v3.json"),
                          "--start", "N07", "--robot", "physical-test-camera-loss", "--enable-motors",
                          "--no-arm", "--debug-every", "0", "--out", out])
        self.assertEqual(robot.commands, [])
        self.assertGreaterEqual(robot.stops, 3)   # waiting, camera failure and final shutdown
        self.assertEqual(link.states[-1]["error"], "camera_unavailable")

    def test_goto_camera_failure_stops_after_driving(self):
        import numpy as np
        from agv import explore
        from agv.hw import JetbotMotors

        robot = FakeRobot()
        with patch.dict(sys.modules, {"jetbot": SimpleNamespace(Robot=lambda: robot)}):
            motors = JetbotMotors(driver="jetbot", trim=0.1)
        frame = np.full((240, 320, 3), 255, dtype=np.uint8)
        frame[:, 150:170] = 0
        frames = iter([frame, None])
        camera = SimpleNamespace(read=lambda: next(frames), close=Mock())
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        with tempfile.TemporaryDirectory() as out, patch.object(explore, "open_camera", return_value=camera), \
                patch.object(explore, "make_motors", return_value=motors):
            rc = explore.main(["--mode", "goto", "--map", os.path.join(root, "maps", "mat_ssafy_v3.json"),
                               "--start", "N07", "--to", "N01", "--enable-motors", "--no-arm",
                               "--debug-every", "0", "--out", out])
        self.assertEqual(rc, 1)
        self.assertTrue(any(left or right for left, right in robot.commands))
        self.assertGreaterEqual(robot.stops, 3)   # startup, camera failure and final shutdown
        camera.close.assert_called_once_with()

    def test_failed_serve_start_closes_camera_stops_motors_and_link(self):
        from agv import explore, link as link_module
        from agv.hw import JetbotMotors

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        for failure in ("tls", "connect", "tasks"):
            with self.subTest(failure=failure):
                robot = FakeRobot()
                with patch.dict(sys.modules, {"jetbot": SimpleNamespace(Robot=lambda: robot)}):
                    motors = JetbotMotors(driver="jetbot", trim=0.1)
                camera = SimpleNamespace(read=Mock(), close=Mock())
                link = Mock()
                factory = Mock(return_value=link)
                if failure == "tls":
                    factory.side_effect = OSError("CA unavailable")
                elif failure == "connect":
                    link.start.side_effect = OSError("broker unavailable")
                with tempfile.TemporaryDirectory() as out, patch.object(explore, "open_camera", return_value=camera), \
                        patch.object(explore, "make_motors", return_value=motors), \
                        patch.object(link_module, "MqttLink", factory), \
                        patch.object(explore, "_make_tasks", side_effect=RuntimeError("task setup failed")) as tasks, \
                        patch("agv.arm.apply_saved") as startup:
                    args = ["--mode", "serve", "--map", os.path.join(root, "maps", "mat_ssafy_v3.json"),
                            "--start", "N07", "--robot", "physical-test-startup", "--enable-motors",
                            "--debug-every", "0", "--out", out]
                    if failure == "tasks":
                        explore.main(args + ["--tasks"], task_controller=Mock())
                        tasks.assert_called_once()
                    else:
                        explore.main(args + ["--no-arm"])
                        tasks.assert_not_called()
                    startup.assert_not_called()
                    with io.open(os.path.join(out, "events.jsonl"), encoding="utf-8") as f:
                        self.assertEqual(json.loads(f.readlines()[-1])["reason"], "link_unavailable")
                self.assertEqual(robot.commands, [])
                self.assertGreaterEqual(robot.stops, 2)
                camera.close.assert_called_once_with()
                camera.read.assert_not_called()
                if failure == "tls":
                    link.stop.assert_not_called()
                else:
                    link.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
