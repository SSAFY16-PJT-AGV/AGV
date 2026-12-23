"""Flight recording never uses the physical camera or motors."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from agv import explore
from agv.steering_log import SteeringLog


def runner():
    an = SimpleNamespace(rows=[(20, [8.5, 23.5])], ctrl_idx=0, widths=[[4, 6]],
                         raw_all=[[(7, 10), (21, 26)]], v_max=58.5)
    return SimpleNamespace(state="follow", last_an=an, choice=None, lost_s=0.,
                           patch=SimpleNamespace(active=None),
                           junc=SimpleNamespace(in_split=False, fork_ahead=False, state="one"),
                           steering_trace=dict(reason="track", candidates=[8.5, 23.5],
                                               target=np.float32(8.5)))


def records(folder):
    return [json.loads(line) for line in (folder / "steering.jsonl").read_bytes().splitlines()]


def images(folder):
    return sorted((folder / "steering-frames").glob("*.png"))


class SteeringLogTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.frame = np.arange(32*32*3, dtype=np.uint8).reshape(32, 32, 3)
        self.run_state = runner()

    def recorder(self, **kwargs):
        log = SteeringLog(self.out, **kwargs)
        self.addCleanup(log.close)
        return log

    def sample(self, log, i):
        log.capture(i, 31.0+i/20., .05, self.frame, self.run_state, .42123, -.0512)

    def test_lossless_before_during_after_event_and_original_values(self):
        log = self.recorder(pre=2, post=1)
        original = self.frame.copy()
        for i in range(8):
            self.run_state.steering_trace["switched"] = i == 3
            self.run_state.steering_trace["candidates"][0] = i
            self.run_state.last_an.raw_all[0][0] = (i, 10)
            self.sample(log, i)
            self.frame += 1
        log.close()
        self.assertEqual([int(p.stem) for p in images(self.out)], [1, 2, 3, 4])
        for p in images(self.out):
            actual = cv2.imdecode(np.fromfile(str(p), np.uint8), cv2.IMREAD_COLOR)
            np.testing.assert_array_equal(actual, original+int(p.stem))
        rows = records(self.out)
        self.assertEqual([r["frame"] for r in rows], list(range(8)))
        row = rows[3]
        self.assertEqual((row["ts"], row["dt"], row["left"], row["right"]),
                         (31.15, .05, .42123, -.0512))
        self.assertEqual(row["raw_all"][0][0], [3, 10])
        self.assertEqual(row["decision"]["candidates"], [3, 23.5])
        self.assertEqual(row["decision"]["target"], 8.5)
        self.assertTrue(row["decision"]["switched"])

    def test_capture_all_junction_types_and_loss_without_filming_an_idle_patch(self):
        log = self.recorder(pre=0, post=0)
        r = self.run_state
        self.sample(log, 0)
        r.patch.active = "arbitrary"
        self.sample(log, 1)
        r.patch.active = None
        r.junc.in_split = True
        self.sample(log, 2)
        r.junc.in_split = False
        r.steering_trace["uncertain"] = True
        self.sample(log, 3)
        r.steering_trace = None
        r.lost_s = .1
        self.sample(log, 4)
        r.state = "hold"
        r.patch.active = "arbitrary"
        for i in range(5, 10):
            self.sample(log, i)
        log.close()
        self.assertEqual([int(p.stem) for p in images(self.out)], [1, 2, 3, 4, 5])
        self.assertIsNone(records(self.out)[4]["decision"])

    def test_bounded_rolling_storage_keeps_latest_evidence(self):
        self.run_state.junc.fork_ahead = True
        sample_bytes = cv2.imencode(".png", self.frame, [cv2.IMWRITE_PNG_COMPRESSION, 1])[1].nbytes
        log = self.recorder(image_bytes=2*sample_bytes, log_bytes=1300)
        for i in range(12):
            self.sample(log, i)
        log.close()
        self.assertEqual([int(p.stem) for p in images(self.out)], [10, 11])
        self.assertEqual(records(self.out)[-1]["frame"], 11)
        self.assertLessEqual((self.out / "steering.jsonl").stat().st_size, 1300)
        self.assertTrue((self.out / "steering-prev.jsonl").is_file())

    def test_slow_writer_does_not_block_control_or_hide_overflow(self):
        entered = Event()
        release = Event()
        self.run_state.steering_trace["uncertain"] = True
        log = self.recorder(queue_size=1)
        encode = cv2.imencode

        def wait(*args):
            entered.set()
            release.wait(3)
            return encode(*args)

        with patch("agv.steering_log.cv2.imencode", side_effect=wait):
            self.sample(log, 0)
            try:
                self.assertTrue(entered.wait(1))
                self.sample(log, 1)
                self.sample(log, 2)
                self.assertEqual(log.dropped, 1)
            finally:
                release.set()
                log.close()
        self.assertEqual([r["frame"] for r in records(self.out)], [0, 1])
        self.assertEqual(json.loads((self.out / "steering-summary.json").read_bytes())["dropped"], 1)

    def test_encoder_failure_does_not_silence_subsequent_commands(self):
        log = self.recorder()
        self.run_state.steering_trace["uncertain"] = True
        with patch("agv.steering_log.cv2.imencode", side_effect=OSError("encode failed")):
            for i in range(4):
                self.sample(log, i)
            log.close()
        self.assertEqual([r["frame"] for r in records(self.out)], [0, 1, 2, 3])
        summary = json.loads((self.out / "steering-summary.json").read_bytes())
        self.assertEqual(summary["missed_images"], 4)
        self.assertIn("encode failed", summary["image_error"])

    def test_record_flag_controls_explore_hook(self):
        for enabled in (False, True):
            folder = self.out / str(enabled)
            cam = SimpleNamespace(fps=20., close=lambda: None)
            frames = iter([np.zeros((240, 320, 3), np.uint8), None])
            cam.read = lambda: next(frames)
            args = ["--camera", "video:memory", "--no-arm", "--debug-every", "0", "--out", str(folder)]
            with patch.object(explore, "open_camera", return_value=cam), patch.object(cv2, "VideoWriter"):
                explore.main(args + (["--record"] if enabled else []))
            self.assertEqual((folder / "steering.jsonl").is_file(), enabled)
            if enabled:
                self.assertEqual([(r["frame"], r["left"], r["right"]) for r in records(folder)],
                                 [(0, 0., 0.)])
