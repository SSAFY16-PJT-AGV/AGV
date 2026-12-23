"""N06 정지와 정방향 N03 정지의 오프라인 회귀 검사.

    python -B -m unittest field02.test_n03_plan -v

팀 Mat과 ExploreRunner의 출력만 메모리에서 적분한다. 제어 신호는 기기로
보내지 않는다. 가상 노면과 렌즈는 실제 정지 위치나 출발 허가를 증명하지 않는다.
"""
import math
import unittest

from agv import robotcfg
from agv.linecam import DEFAULT_CONFIG, analyze, merge_config
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner
from field02.test_n06_plan import MemoryLog
from sim.mat.run_sim import CAM, Mat
from sim.mat.v3_scenarios import CFG, MAP, MAT


ROUTE = ['N06', 'J06', 'J07', 'N03']
ZERO = (0., 0.)


def camera_example(control_y, distance, width_factor):
    """Constrain a single ground row in Mat.camera_view's perspective model.

    The two widths are a sensitivity parameter, not physical lens calibration.
    The team's unmodified image is 320 x 240. Ground depth varies projectively.
    """
    span = CAM['far_mm'] - CAM['near_mm']
    ratio = CAM['far_width_mm'] / CAM['near_width_mm']
    fraction = (239 - control_y) / (239 - control_y + control_y * ratio)
    near = distance - fraction * span
    return dict(near_mm=near, far_mm=near + span,
                near_width_mm=CAM['near_width_mm'] * width_factor,
                far_width_mm=CAM['far_width_mm'] * width_factor)


class Trial:
    """No devices, orders or files. Kinematics mirror sim/mat/run_sim.py."""
    def __init__(self, mat, camera, cfg, start, hz=30, before=0., speed_ratio=1.):
        self.nav = Navigator(NavMap.load(MAP), start=start, start_dir='f',
                             stop_offset_mm=cfg['patch']['length_mm'] / 2.,
                             hold_at_end=bool(before))
        if before:
            self.nav.set_goal('N06')
        else:
            self.nav.set_route(ROUTE)
        self.runner = ExploreRunner(cfg, MemoryLog(), explorer=self.nav,
                                    robot_id='sim-n03', speed_mm_s=150.)
        self.runner.follow.reacquire()
        self.mat, self.camera = mat, camera
        self.dt, self.scale = 1. / hz, speed_ratio
        self.centers = {p['node']: p['center'] for p in mat.d['patches']}
        x, y = self.centers['N06']
        self.pose = (x + before, y, math.pi)  # west from the N08 side
        self.outputs = []
        self.states = []
        self.max_line_loss = 0.

    def error(self, node):
        x, y = self.centers[node]
        return math.hypot(self.pose[0] - x, self.pose[1] - y)

    def events(self, kind):
        return [e for e in self.runner.log.events if e['type'] == kind or e.get('msg') == kind]

    def step(self):
        r = self.runner
        frame = self.mat.camera_view(self.pose, self.camera)
        left, right = r.step(frame, self.dt)
        self.outputs.append((left, right))
        self.states.append(r.state)
        self.max_line_loss = max(self.max_line_loss, r.lost_s)
        x, y, angle = self.pose
        angle += (right - left) * 500. * self.scale * self.dt / 140.
        advance = (left + right) * 250. * self.scale * self.dt
        self.pose = (x + advance * math.cos(angle), y + advance * math.sin(angle), angle)
        r.log.clock.t += self.dt

    def until_stop(self):
        for _ in range(round(9. / self.dt)):
            self.step()
            if self.runner.finished or self.runner.state == 'hold':
                return
        raise AssertionError('No stop in the simulated interval')


class TestN03Plan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.team = merge_config(DEFAULT_CONFIG, CFG)
        cls.original = Mat(MAT)
        cls.cfg = robotcfg.resolve(robot='physical-2').cfg
        cls.example = Mat(MAT)
        for patch in cls.example.d['patches']:
            if patch['node'] in ('N06', 'N03'):
                patch['size'] = [cls.cfg['patch']['length_mm']] * 2
        cls.example.image = cls.example.render()
        cls.camera = camera_example(193, cls.cfg['geom']['ctrl_ahead_mm'], 2.)

    def check_arrival(self, trial, expected_colors):
        self.assertEqual(trial.runner.finish_reason, 'nav_arrived')
        self.assertTrue(trial.runner.finished)
        self.assertEqual(trial.outputs[-1], ZERO)
        self.assertEqual(trial.nav.where()['last_node'], 'N03')
        self.assertEqual(trial.nav.relocalized, 0)
        self.assertFalse(trial.events('nav_off_route'))
        self.assertFalse(trial.events('cross'))
        self.assertIsNone(trial.runner.pending)
        self.assertIsNone(trial.nav.spur)
        self.assertEqual(trial.max_line_loss, 0.)
        self.assertLessEqual(set(trial.states), {'follow', 'hold'})
        self.assertEqual([e['choice'] for e in trial.events('nav_choice')], ['left'])
        self.assertEqual([e['choice'] for e in trial.events('split')], ['left'])
        self.assertEqual([e['color'] for e in trial.events('patch')], expected_colors)
        self.assertLess(trial.error('N03'), trial.runner.cfg['patch']['length_mm'] / 2.)

    def test_geometry_and_color_are_distinct_from_map_odometry(self):
        trial = Trial(self.example, self.camera, self.cfg, 'J06')
        graph = trial.nav.m
        self.assertEqual(graph.by_color['yellow'], 'N06')
        self.assertEqual(graph.by_color['red'], 'N03')
        self.assertEqual(graph.nodes['J06']['branches']['left'], 'E8')
        self.assertEqual(graph.edges['E8']['to'], 'J07')
        self.assertEqual(graph.kind('J07'), 'merge')
        self.assertLess(graph.edges['E9']['len'], self.cfg['patch']['length_mm'] / 2.)
        # The virtual ink starts diverging before the estimated split node.
        x = trial.centers['N06'][0]
        distance = x - self.example.nodes['J06'][0]
        self.assertAlmostEqual(distance, 217.9)
        self.assertLess(distance, self.cfg['geom']['ctrl_ahead_mm'])
        self.assertGreater(graph.edges['E7']['len'], self.cfg['geom']['ctrl_ahead_mm'])
        self.assertAlmostEqual(trial.error('N03'), 800.)
        scan = analyze(self.example.camera_view(trial.pose, self.camera), self.cfg)
        self.assertEqual(scan.rows[scan.ctrl_idx][0], 193)
        self.assertEqual(scan.patch_fracs['yellow'], 0.)

    def test_restarting_before_an_already_passed_patch_selects_wrong_branch(self):
        # start means the NEXT node to observe. Here no yellow remains ahead.
        # Stop the negative test at the first incorrect choice.
        trial = Trial(self.example, self.camera, self.cfg, 'N06')
        for _ in range(30):
            trial.step()
            if trial.events('nav_choice'):
                break
        self.assertFalse(trial.events('patch'))
        self.assertEqual([e['choice'] for e in trial.events('nav_choice')], ['right'])
        self.assertFalse(trial.runner.finished)

    def test_confirmed_center_next_observation_is_j06(self):
        # Only valid if stationary N06, heading and route have been established
        # independently. No synthetic on_patch event is injected.
        trial = Trial(self.example, self.camera, self.cfg, 'J06')
        self.assertEqual(trial.nav.where()['next_node'], 'J06')
        trial.until_stop()
        self.check_arrival(trial, ['red'])
        self.assertTrue(all(0. < v <= .45 for pair in trial.outputs[:-1] for v in pair))
        self.assertEqual(len(trial.events('merge')), 1)
        self.assertTrue(trial.events('tee'))  # shelf spur after red, not a pivot
        # A possible crossing delays the merge and patch records. A provisional
        # red stop request alone cannot prove arrival or even confirm a merge.
        early, = trial.events('nav_reached_early')
        merge, = trial.events('merge')
        patch, = trial.events('patch')
        end, = trial.events('end')
        self.assertEqual(early['node'], 'N03')
        self.assertLess(early['seq'], merge['seq'])
        self.assertLess(merge['seq'], patch['seq'])
        self.assertLess(patch['seq'], end['seq'])

    def test_two_stops_preserve_n06_observation(self):
        # Compare the original team simulation and an example at the measured
        # controller-row depth. Observe the raw runner, not a hardware permit.
        for mat, camera, cfg, offset, fps in (
                (self.original, CAM, self.team, 270., 20),
                (self.example, self.camera, self.cfg, 335., 30)):
            with self.subTest(control=cfg['geom']['ctrl_ahead_mm']):
                trial = Trial(mat, camera, cfg, 'N06', hz=fps, before=offset)
                trial.until_stop()
                self.assertEqual(trial.runner.state, 'hold')
                self.assertTrue(trial.nav.holds_for('N06'))
                self.assertEqual(trial.outputs[-1], ZERO)
                self.assertLess(trial.error('N06'), 10.)
                self.assertEqual([e['color'] for e in trial.events('patch')], ['yellow'])
                self.assertEqual(trial.nav.where()['next_node'], 'J06')
                self.assertFalse(trial.events('nav_choice'))
                trial.nav.hold_at_end = False
                trial.nav.set_route(ROUTE)
                self.assertTrue(trial.runner.resume())
                trial.until_stop()
                self.check_arrival(trial, ['yellow', 'red'])
                self.assertEqual([e['node'] for e in trial.events('stop_planned')], ['N06', 'N03'])
                if mat is self.example:
                    # The simulator can arrive despite exceeding the separate
                    # trial guard. Do not treat this as a guarded success.
                    self.assertGreater(max(max(pair) for pair in trial.outputs), .45)

    def test_speed_error_can_expose_split_before_first_stop(self):
        trial = Trial(self.example, self.camera, self.cfg, 'N06', before=335., speed_ratio=1.15)
        trial.until_stop()
        self.assertEqual(trial.runner.state, 'hold')
        self.assertGreater(trial.error('N06'), 40.)
        self.assertLess(trial.events('nav_choice')[0]['seq'], trial.events('hold')[0]['seq'])
        self.assertFalse(trial.events('resume'))


if __name__ == '__main__':
    unittest.main()
