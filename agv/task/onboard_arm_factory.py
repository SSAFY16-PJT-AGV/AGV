"""Build the task arm from a single explicitly supplied controller.

No physical controller is installed by this module. Sharing an object does
not itself enforce cross-process ownership or make its methods safe.
"""
from .arm_driver import ThreadedArm
from .grip import OnboardGrip
from .onboard_command_cycle import OnboardCommandCycle


def make_onboard_arm(controller, initial_angles):
    if not all(callable(getattr(controller, name, None))
               for name in ('move_pose', 'read_pose', 'run_stage')):
        raise ValueError('controller must own pose, feedback, and grip stages')
    return ThreadedArm(controller.move_pose,
                       grip_fn=OnboardGrip(OnboardCommandCycle(controller.run_stage)),
                       read_fn=controller.read_pose, servo_angles=initial_angles)
