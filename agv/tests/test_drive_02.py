# -*- coding: utf-8 -*-
"""No camera, arm, motors, broker or filesystem writes."""
import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from agv import arm, robotcfg
from agv.link import FakeLink, LinkController
from agv.nav import NavMap
from agv.runner import ExploreRunner
from agv.spur_start import SpurNavigator
from agv.tools import drive_02 as drive


class Drive02Tests(unittest.TestCase):
    check = ["check", "--start", "D08"]
    serve = ["serve", "--start", "D08", "--max-time", "120", "--enable-motors"]
    calibrate = ["calibrate", "--ctrl-mm", "111", "--patch-mm", "123", "--write"]

    def replace(self, context):
        self.addCleanup(context.stop)
        return context.start()

    def setUp(self):
        self.replace(patch.dict(os.environ, {}, clear=True))
        self.local = self.replace(patch.object(robotcfg, "_read_id_file", return_value="physical-2"))
        path = robotcfg.robot_config_path(drive.ROBOT)
        read_json = robotcfg.read_json
        self.profile = read_json(path)
        self.profile["geom"] = {"ctrl_ahead_mm": 111, "patch_ahead_mm": 123}
        self.profile["robot"]["speed_mm_s"] = 139
        self.profile["arm"]["drive_measured_deg"] = {"1": -2.0, "5": 24.8}
        self.replace(patch.object(robotcfg, "read_json", side_effect=lambda p:
                                  self.profile if p == path else read_json(p)))
        self.save = self.replace(patch.object(robotcfg, "update"))
        self.read_pose = self.replace(patch.object(arm, "read_pose", return_value={"1": -2., "5": 24.8}))
        self.replace(patch.object(arm, "move", side_effect=AssertionError("no servo movement")))
        self.explore = self.replace(patch("agv.explore.main", return_value=0))
        self.tty = self.replace(patch("sys.stdin.isatty", return_value=True))
        self.confirm = self.replace(patch("builtins.input", return_value="physical-2 D08"))
        self.output = io.StringIO()
        for stream in (redirect_stdout(self.output), redirect_stderr(self.output)):
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)

    def refused(self, args):
        with self.assertRaises(SystemExit) as exc:
            drive.main(args)
        self.assertEqual(exc.exception.code, 2)
        self.explore.assert_not_called()

    def test_offline_check_all_origins_without_identity(self):
        self.local.return_value = None
        for start in drive.STARTS:
            self.assertEqual(drive.main(["check", "--start", start]), 0)
        self.assertIn("D08 → N08 (skyblue)", self.output.getvalue())
        self.confirm.assert_not_called()
        self.read_pose.assert_not_called()
        self.explore.assert_not_called()

    def test_local_identity_required_and_environment_cannot_replace_it(self):
        os.environ[robotcfg.ENV] = "physical-2"
        for marker in (None, "physical-1"):
            self.local.return_value = marker
            self.refused(self.serve)
        self.local.return_value = "physical-2"
        os.environ[robotcfg.ENV] = "physical-1"
        self.refused(self.serve)

    def test_cannot_skip_motor_or_time_guard_or_add_tasks(self):
        self.refused(self.check + ["--enable-motors"])
        self.refused(self.serve[:-1])
        self.refused(self.serve[:-1] + ["--enable"])
        self.refused(self.serve[:3] + ["--enable-motors"])
        for bad in ("0", "-2", "inf", "nan"):
            self.refused(self.serve[:4] + [bad, "--enable-motors"])
        for extra in (["--tasks"], ["--robot", "physical-1"], ["--mqtt-host", "remote"]):
            self.refused(self.serve + extra)
        for start in ("N08", "J01", "D09"):
            self.refused(["check", "--start", start])

    def test_tty_and_exact_confirmation(self):
        self.tty.return_value = False
        self.refused(self.serve)
        self.confirm.assert_not_called()
        self.tty.return_value = True
        self.confirm.return_value = "physical-2 D07"
        self.refused(self.serve)
        self.confirm.side_effect = EOFError
        self.assertEqual(drive.main(self.serve), 2)
        self.explore.assert_not_called()

    def test_no_other_credentials_or_reconcile(self):
        for name in ("MQTT_USERNAME", "MQTT_PASSWORD", "MQTT_TLS_CA", "AGV_RECONCILE_ISOLATED"):
            with patch.dict(os.environ, {name: "1"}):
                self.refused(self.serve)
        self.confirm.assert_not_called()

    def test_wrong_profile_or_lens_rejected(self):
        read = robotcfg.read_json
        for path, value in ((robotcfg.robot_config_path(drive.ROBOT), {"robot": {"id": "physical-1"}}),
                            (robotcfg.calib_path(drive.ROBOT), {"capture_size": [640, 480]})):
            with patch.object(robotcfg, "read_json", side_effect=lambda p: value if p == path else read(p)):
                self.refused(self.serve)

    def test_legacy_arm_only_profile_reports_missing_measurements_without_touching_hardware(self):
        self.profile = {"arm": {"servo_angles": {"1": -3.8, "5": 37.9}}}
        self.assertEqual(drive.main(self.check), 0)
        self.assertIn("serve 차단", self.output.getvalue())
        self.assertIn("geom.ctrl_ahead_mm", self.output.getvalue())
        self.assertIn("robot.speed_mm_s", self.output.getvalue())
        self.refused(self.serve)
        self.confirm.assert_not_called()
        self.read_pose.assert_not_called()

    def test_common_speed_and_two_charging_patch_lengths_are_not_calibration(self):
        self.profile["robot"].pop("speed_mm_s")
        self.profile["patch"] = {"length_mm_by_color": {"pink": 149, "skyblue": 149}}
        self.refused(self.serve)
        self.profile["patch"]["length_mm"] = 118
        self.assertEqual(drive.main(self.serve), 0)
        self.explore.assert_called_once()

    def test_measured_regular_patches_keep_charging_lengths_and_initial_speed(self):
        self.profile["robot"].pop("speed_mm_s")
        self.profile["patch"] = {"length_mm": 150}
        self.profile["geom"] = {"ctrl_ahead_mm": 278, "patch_ahead_mm": 260}
        _, cfg = drive.check_profile("D06", True)
        self.assertEqual(cfg["geom"]["patch_ahead_mm"], 260)
        self.assertEqual(cfg["geom"]["ctrl_ahead_mm"], 278)
        self.assertEqual(cfg["patch"]["length_mm"], 150)
        self.assertEqual(cfg["patch"]["length_mm_by_color"], {"pink": 149, "skyblue": 149})
        self.assertEqual(cfg["robot"]["speed_mm_s"], 150)
        self.read_pose.assert_not_called()
        self.explore.assert_not_called()

    def test_reference_or_lens_pose_cannot_stand_in_for_measured_pose(self):
        self.profile["arm"].pop("drive_measured_deg")
        self.refused(self.serve)
        self.confirm.assert_not_called()

    def test_unreadable_or_mismatched_live_pose_cannot_start(self):
        self.profile["arm"] = {"servo_angles": {"1": -3.8, "5": 37.9}}
        for actual in ({"1": -3.8, "5": 24.8}, {"1": -3.8, "5": None},
                       {"1": 0, "5": 37.9}, {"1": float("nan"), "5": 37.9}):
            self.read_pose.return_value = actual
            self.refused(self.serve)
        self.read_pose.side_effect = RuntimeError("no serial port")
        self.refused(self.serve)

    def test_calibration_preserves_old_servo_command_and_backs_up_only_robot_profile(self):
        saved = {"1": -3.8, "5": 37.9}
        self.profile = {"arm": {"servo_angles": saved}, "robot": {"trim": .015}}
        self.assertEqual(drive.main(self.calibrate + ["--speed-mm-s", "139"]), 0)
        self.read_pose.assert_called_once_with(("1", "5"))
        self.save.assert_called_once()
        path, mutate, robot = self.save.call_args[0]
        self.assertEqual((path, robot), (robotcfg.robot_config_path("physical-2"), "physical-2"))
        mutate(self.profile)
        self.assertEqual(self.profile["robot"]["speed_mm_s"], 139)
        self.assertEqual(self.profile["robot"]["trim"], .015)
        self.assertEqual(self.profile["geom"], {"ctrl_ahead_mm": 111, "patch_ahead_mm": 123})
        self.assertEqual(self.profile["arm"]["servo_angles"], saved)
        self.assertEqual(self.profile["arm"]["drive_measured_deg"], self.read_pose.return_value)
        self.explore.assert_not_called()
        self.assertEqual(drive.main(self.serve), 0)

    def test_calibration_refuses_bad_inputs_or_missing_identity_without_writing(self):
        self.refused(self.calibrate)
        self.refused(self.calibrate[:-1] + ["--patch-length-mm", "118"])
        self.refused(self.calibrate + ["--patch-length-mm", "nan"])
        self.refused(self.calibrate + ["--speed-mm-s", "0"])
        self.local.return_value = None
        self.refused(self.calibrate + ["--speed-mm-s", "139"])
        self.read_pose.assert_not_called()
        self.save.assert_not_called()

    def test_invalid_measurements_and_unsafe_reconnect_rejected(self):
        for section, key, value in (("robot", "speed_mm_s", float("nan")),
                                    ("robot", "invert_left", "false"),
                                    ("follow", "base_speed", 2),
                                    ("geom", "ctrl_ahead_mm", -1),
                                    ("link", "resume_after_reconnect", True),
                                    ("link", "link_loss_s", float("inf"))):
            res = robotcfg.resolve(robot=drive.ROBOT)
            res.cfg[section][key] = value
            with patch.object(robotcfg, "resolve", return_value=res):
                self.refused(self.serve)
        self.confirm.assert_not_called()

    def test_identity_changed_while_awaiting_confirmation(self):
        def change_identity(prompt):
            self.local.return_value = "physical-1"
            return "physical-2 D08"
        self.confirm.side_effect = change_identity
        self.refused(self.serve)

    def test_fixed_serve_uses_no_arm_and_propagates_exit(self):
        self.explore.return_value = 1
        self.assertEqual(drive.main(self.serve), 1)
        self.read_pose.assert_called_once_with(("1", "5"))
        self.explore.assert_called_once_with([
            "--mode", "serve", "--robot", "physical-2", "--map", drive.MAP,
            "--start", "D08", "--mqtt-host", "127.0.0.1", "--mqtt-port", "28959",
            "--no-arm", "--max-time", "120.0", "--enable-motors"])

    def test_real_controller_with_in_memory_link_waits_for_empty_order(self):
        cfg = robotcfg.resolve(robot=drive.ROBOT).cfg
        self.assertEqual(cfg["robot"]["id"], "physical-2")
        self.assertIsNone(arm.saved_pose(cfg))
        m = NavMap.load(drive.MAP)
        nav = SpurNavigator(m, "D08", hold_at_end=True)
        runner = ExploreRunner(cfg, Mock(), explorer=nav, robot_id=drive.ROBOT)
        link = FakeLink(drive.ROBOT)
        link.publish_observation = Mock()
        link.enable_route_hold = Mock()
        link.hold_ready = True
        ctl = LinkController(link, nav, m.raw, start_node="D08")
        ctl.attach(runner)
        ctl.step()
        state = link.states[-1]
        link.enable_route_hold.assert_called_once_with()
        self.assertEqual((state["status"], state["last_node"], state["pose"]["src"]),
                         ("IDLE", "D08", "start"))
        self.assertEqual(state["map_id"], "mat_ssafy_v3@v0")
        self.assertTrue(state["hold_ready"])
        self.assertEqual(state["task_capabilities"], {"observe": False, "pick_place": False})
        order = dict(order_id="trip", seq=1, map_id=state["map_id"], nodes=["D08", "N08", "N06"],
                     released_until="N06", action_at_end={"type": "none"})
        for bad in (dict(order, released_until="N08"), dict(order, action_at_end={"type": "pick"})):
            link.send(bad)
            ctl.step()
            self.assertEqual(runner.state, "hold")
            self.assertIsNone(ctl.book.current)
        link.send(order)
        ctl.step()
        self.assertEqual(ctl.book.current, order)
        self.assertEqual(runner.state, "follow")


if __name__ == "__main__":
    unittest.main()
