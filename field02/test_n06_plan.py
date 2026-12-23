"""N08 쪽에서 N06으로 접근해 왼쪽 선반을 향한 뒤 정지하는 조건의 회귀 검사.

python -B -m unittest field02.test_n06_plan -v

1. 팀 가상 카메라와 2호기 조향 판정 거리를 비교한다.
2. 첫 화면에서 이미 노랑이 검출될 때 패치 앞쪽 경계를 알 수 있는지 검사한다.
3. 팀의 기존 회전 완료와 다음 프레임의 가지 진입을 구별한다.

전부 메모리 안에서 계산한다. 통과는 실기 출발 승인을 뜻하지 않는다.
"""
import json
import math
from pathlib import Path
import unittest

import cv2
import numpy as np

from agv import robotcfg
from agv.linecam import DEFAULT_CONFIG, PatchTracker, analyze, merge_config
from agv.nav import NavMap, Navigator
from agv.perception.camera import CameraModel
from agv.runner import ExploreRunner
from agv.tools.benchgrip import bench_config, bench_transform
from sim.mat.run_sim import CAM, Mat, SimClock
from sim.mat.v3_scenarios import CFG, MAP, MAT
from field02.n06_stop import N06Stop


ROOT = Path(__file__).resolve().parents[1]
DT = .05


class MemoryLog:
    def __init__(self):
        self.clock = SimClock()
        self.events = []

    def log(self, type_, odo_mm=None, **fields):
        row = dict(fields, type=type_, odo_mm=odo_mm, seq=len(self.events))
        self.events.append(row)
        return row


def virtual_runner(cfg, destination):
    """Run the unmodified team's navigation and line tracking, no device adapter."""
    nav = Navigator(NavMap.load(MAP), start='N06', start_dir='f',
                    stop_offset_mm=cfg['patch']['length_mm'] / 2.)
    if destination == 'N06':
        nav.set_goal('N06')
    elif destination == 'D06':
        nav.set_route(['N06', 'D06'])
    else:
        raise ValueError('unexpected destination')
    return ExploreRunner(cfg, MemoryLog(), explorer=nav, robot_id='sim-n06')


class TestN06Plan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mat = Mat(MAT)
        cls.patch = next(p for p in cls.mat.d['patches'] if p['node'] == 'N06')
        cls.cx, cls.cy = cls.patch['center']  # simulator y goes up
        cls.team = merge_config(DEFAULT_CONFIG, CFG)
        cls.physical = robotcfg.resolve(robot='physical-2').cfg

    def test_1_short_spur_requires_a_visible_alignment_reference(self):
        nav = NavMap.load(MAP)
        self.assertEqual(nav.spur_parent('D06'), 'N06')
        self.assertEqual(nav.spur_side_at('N06', 'f'), 'left')
        self.assertEqual(nav.spur_side_at('N06', 'r'), 'right')
        length = nav.spur_length('D06')
        self.assertEqual(length, 148.)
        self.assertLess(self.team['geom']['ctrl_ahead_mm'], length)
        self.assertGreater(self.physical['geom']['ctrl_ahead_mm'], length)
        # On the team's synthetic camera, the line still crosses the control row.
        aligned = self.mat.camera_view((self.cx, self.cy, 1.5 * math.pi), CAM)
        scan = analyze(aligned, self.team)
        centers = scan.rows[scan.ctrl_idx][1]
        self.assertEqual(len(centers), 1)
        self.assertAlmostEqual(centers[0], scan.w / 2, delta=2.)

        # Independent plausibility check, using archived bench geometry. Its lens
        # height/offset may differ at driving tilt. Never use it to set the arm.
        bench, _, old_pose = bench_config()
        calib = robotcfg.read_json(robotcfg.calib_path('physical-2'))
        camera = CameraModel.from_calib(calib, calib['runtime_size'])
        for pose in (self.physical['arm']['drive_measured_deg'], old_pose):
            rotation, origin = bench_transform(bench['robot_geom'], pose)
            tip = rotation.T.dot(np.array([length, 0., 0.]) - origin)
            _, y = camera.project([tip])[0]
            self.assertGreater(y, camera.size[1] - 1,
                               'Reassess tip visibility after calibration changes')

    def test_2_already_yellow_does_not_establish_an_entry_edge(self):
        # Two different poses, both already yellow on their very first frame.
        # A repeated still tests the classifier only, never real motion or timing.
        estimates = []
        for distance in (90., 150.):
            image = self.mat.camera_view((self.cx + distance, self.cy, math.pi), CAM)
            scan = analyze(image, self.physical)
            self.assertGreater(scan.patch_fracs['yellow'], self.physical['patch']['on_frac'])
            tracker = PatchTracker(self.physical)
            votes = self.physical['patch']['on_frames']
            self.assertEqual([tracker.update(scan) for _ in range(votes)],
                             [None] * (votes - 1) + ['yellow'])
            runner = virtual_runner(self.physical, 'N06')
            for _ in range(votes):
                runner.step(image, DT)
            estimates.append(runner._stop_req['pos'])
        assumed = self.physical['geom']['patch_ahead_mm'] + self.physical['patch']['length_mm'] / 2
        self.assertEqual(estimates, [assumed, assumed])
        # Same estimate for different positions cannot locate the vehicle.
        # These pictures do not reconstruct the Jetson's actual distance.

    def test_2_saved_stationary_frame_if_present(self):
        files = sorted((ROOT / '.field' / '02').glob('ground-1797993757985005500-21492/frame.json'))
        if not files:
            self.skipTest('no local stationary measurement')
        header = json.loads(files[-1].read_text(encoding='utf8'))
        self.assertEqual(header['robot'], 'physical-2')
        self.assertIs(header['motion'], False)
        self.assertEqual(header['angles'], self.physical['arm']['drive_measured_deg'])
        raw = files[-1].with_name('ground.jpg').read_bytes()
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        small = cv2.resize(image, (320, 240), interpolation=cv2.INTER_AREA)
        scan = analyze(small, self.physical)
        self.assertEqual(header['row'], scan.rows[scan.ctrl_idx][0])
        frac = scan.patch_fracs['yellow']
        self.assertAlmostEqual(frac, header['yellow'], delta=.01)
        self.assertGreater(frac, self.physical['patch']['on_frac'],
                           'The latest still no longer represents this starting condition')

    def test_3_stop_at_left_pivot_completion_before_any_spur_advance(self):
        self.check_turn(False)

    def test_explicit_stop_persists_after_turn(self):
        self.check_turn(True)

    def test_interrupted_input_latches_the_stop(self):
        runner = virtual_runner(self.team, 'D06')
        trial = N06Stop(runner)
        self.assertEqual(trial.step(None, DT), (0., 0.))
        self.assertTrue(runner.finished)
        still = self.mat.camera_view((self.cx + 270., self.cy, math.pi), CAM)
        self.assertEqual(trial.step(still, DT), (0., 0.))
        self.assertFalse(trial.entered_left)

    def check_turn(self, stop_at_turn):
        # As in sim/mat/run_sim.py, without random slip or any output files.
        runner = virtual_runner(self.team, 'D06')
        trial = N06Stop(runner) if stop_at_turn else runner
        x, y, angle = self.cx + 270., self.cy, math.pi
        pivot = None
        for _ in range(100):
            frame = self.mat.camera_view((x, y, angle), CAM)
            before = runner.state
            left, right = trial.step(frame, DT)
            if stop_at_turn and trial.terminal_reason:
                self.assertEqual(trial.terminal_reason, 'n06_left_pivot_complete')
            if runner.state == 'pivot' and before != 'pivot':
                self.assertEqual(runner._piv['kind'], 'spur_in')
                self.assertEqual(runner._piv['side'], 'left')
                self.assertEqual(runner.ex.spur['parent'], 'N06')
                self.assertEqual(runner.ex.spur['node'], 'D06')
                self.assertLess(math.hypot(x - self.cx, y - self.cy), 5.)
                pivot = (x, y)
            if before == 'pivot':
                self.assertAlmostEqual(left + right, 0.)
                self.assertLessEqual(left, 0.)
                if runner.state != 'pivot':
                    self.assertEqual((left, right), (0., 0.))
                    break
            velocity = (left + right) * 500. / 2
            angle += (right - left) * 500. / 140. * DT
            x += velocity * math.cos(angle) * DT
            y += velocity * math.sin(angle) * DT
            runner.log.clock.t += DT
        else:
            self.fail('no confirmed left turn within the simulated approach')
        self.assertEqual((x, y), pivot)
        self.assertAlmostEqual(math.degrees(angle), 270., delta=3.)
        self.assertEqual(runner.state, 'follow')
        self.assertEqual(runner.finished, stop_at_turn)
        self.assertEqual([e['color'] for e in runner.log.events if e['type'] == 'patch'], ['yellow'])
        self.assertIn('spur_in_done', [e.get('msg') for e in runner.log.events])
        if stop_at_turn:
            self.assertEqual(runner.finish_reason, 'n06_left_pivot_complete')
            for _ in range(60):
                self.assertEqual(trial.step(frame, DT), (0., 0.))
            self.assertEqual(runner.step(frame, DT), (0., 0.))
            return
        # Counterexample: a single zero result from the stock runner is NOT a
        # latched stop. Inspect the next result only, without integrating it.
        self.assertGreater(sum(runner.step(frame, DT)), 0.)


if __name__ == '__main__':
    unittest.main()
