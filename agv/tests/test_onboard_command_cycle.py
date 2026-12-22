import unittest

from agv.task.grip import OnboardGrip
from agv.task.onboard_command_cycle import OnboardCommandCycle


class Frame:
    def __init__(self, number): self.number = number
    def copy(self): return Frame(self.number)


class FakeStages:
    def __init__(self):
        self.calls = []
        self.fail = None
        self.after = lambda: None

    def run(self, name, cmd, sample):
        self.calls.append((name, cmd['op'], sample['frame'].number))
        if self.fail == name: return {'status': 'unknown'}
        self.after()
        return {'status': 'observed'}


class CommandCycleTests(unittest.TestCase):
    def make(self):
        stages = FakeStages()
        cycle = OnboardCommandCycle(stages.run)
        grip = OnboardGrip(cycle)
        grip.offer_frame(Frame(7))
        stages.after = lambda: grip.offer_frame(Frame(8))
        return stages, cycle, grip

    def test_pick_and_place_call_real_stage_interface_in_order(self):
        stages, cycle, grip = self.make()
        self.assertEqual(grip({'op': 'pick', 'slot': 1}), (True, None))
        self.assertEqual(grip({'op': 'place', 'slot': 1}), (True, None))
        self.assertEqual([x[0] for x in stages.calls],
                         ['verify_empty', 'raise_clearance', 'find_target', 'align',
                          'approach', 'close', 'lift', 'verify_lift',
                          'verify_held', 'lower', 'verify_support', 'release', 'retreat', 'verify_release'])
        self.assertEqual(cycle.state, 'empty')

    def test_failed_lift_does_not_continue_or_allow_place(self):
        stages, cycle, grip = self.make(); stages.fail = 'verify_lift'
        self.assertEqual(grip({'op': 'pick', 'slot': 1}), (False, 'arm_state_unknown'))
        self.assertEqual(grip({'op': 'place', 'slot': 1}), (False, 'arm_state_unknown'))
        self.assertEqual(stages.calls[-1][0], 'verify_lift')
        self.assertEqual(cycle.state, 'unknown')

    def test_place_before_pick_cannot_move(self):
        stages, cycle, grip = self.make()
        self.assertEqual(grip({'op': 'place', 'slot': 1}), (False, 'arm_state_unknown'))
        self.assertEqual(stages.calls, [])

    def test_missing_frame_after_a_phase_prevents_further_motion(self):
        stages, cycle, grip = self.make()
        cycle._frame_timeout = 0.01
        original = stages.run
        def lost(name, cmd, sample):
            result = original(name, cmd, sample)
            if name == 'verify_empty': grip.offer_frame(None)
            return result
        cycle._run = lost
        self.assertEqual(grip({'op': 'pick', 'slot': 1}), (False, 'arm_state_unknown'))
        self.assertEqual([x[0] for x in stages.calls], ['verify_empty'])

    def test_exception_after_possible_motion_latches_unknown(self):
        stages, cycle, grip = self.make()
        def fail(*args): raise RuntimeError('failed after command')
        cycle._run = fail
        self.assertEqual(grip({'op': 'pick', 'slot': 1}), (False, 'arm_state_unknown'))
        self.assertEqual(cycle.state, 'unknown')

    def test_invalid_operation_does_not_run(self):
        stages, cycle, grip = self.make()
        self.assertEqual(grip({'op': 'reset'}), (False, 'arm_state_unknown'))
        self.assertEqual(stages.calls, [])
