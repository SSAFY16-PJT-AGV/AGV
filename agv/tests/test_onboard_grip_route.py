import unittest
from unittest.mock import patch

from agv.task.executor import TaskExecutor
from agv.task.model import Task
from agv.task.grip import OnboardGrip
from agv.task.arm_driver import ThreadedArm


class Frame:
    def __init__(self, value):
        self.value = value
    def copy(self):
        return Frame(self.value)


class OnboardGripRouteTests(unittest.TestCase):
    def test_server_act_receives_latest_frame_copy_and_command(self):
        observed = []
        grip = OnboardGrip(lambda cmd, sample: observed.append((cmd, sample)) or (True, None))
        arm = ThreadedArm(lambda _: None, grip_fn=grip)
        executor = TaskExecutor({}, None, None, arm, {'1': 0}, perceive=lambda *a, **k: None)
        executor.start(Task('load', 'N01', 1, 'cube'), 0)
        executor._enter('act', 0)
        executor._plan = ('pick', type('Slot', (), {'center_mm': (1, 2, 3), 'yaw_deg': 0, 'state': 'cube'})())
        executor._before = type('Before', (), {'pose': None})()
        frame = Frame(7)
        executor.step(0, frame)
        arm._th.join(1)
        frame.value = 9
        self.assertEqual(observed[0][0]['op'], 'pick')
        self.assertEqual(observed[0][1]['frame'].value, 7)
        self.assertEqual(observed[0][1]['sequence'], 1)

    def test_without_backend_never_claims_success(self):
        grip = OnboardGrip()
        grip.offer_frame(Frame(1))
        self.assertEqual(grip({'op': 'pick'}), (False, 'calibration_required'))

    def test_missing_and_stale_frame_do_not_run_backend(self):
        called = []
        grip = OnboardGrip(lambda *_: called.append(True) or (True, None), max_age_s=.5)
        self.assertEqual(grip({'op': 'pick'}), (False, 'onboard_frame_unavailable'))
        with patch('agv.task.grip.time.monotonic', return_value=10):
            grip.offer_frame(Frame(1))
        with patch('agv.task.grip.time.monotonic', return_value=11):
            self.assertEqual(grip({'op': 'pick'}), (False, 'onboard_frame_unavailable'))
        self.assertEqual(called, [])

    def test_missing_frame_invalidates_previous_sample(self):
        grip = OnboardGrip(lambda *_: (True, None))
        grip.offer_frame(Frame(1))
        grip.offer_frame(None)
        self.assertEqual(grip({'op': 'pick'}), (False, 'onboard_frame_unavailable'))

    def test_backend_error_is_unknown(self):
        def fail(*_):
            raise RuntimeError('failed after possible actuation')
        grip = OnboardGrip(fail)
        grip.offer_frame(Frame(1))
        self.assertEqual(grip({'op': 'pick'}), (False, 'arm_state_unknown'))
