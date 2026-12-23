"""Build the task arm from a single explicitly supplied controller.

No physical controller is installed by this module. Sharing an object does
not itself enforce cross-process ownership or make its methods safe.
"""
import threading

from .arm_driver import ThreadedArm
from .grip import OnboardGrip
from .onboard_command_cycle import OnboardCommandCycle


def make_onboard_arm(controller, initial_angles):
    direct = getattr(controller, 'direct_command', False) is True
    required = ('move_pose', 'read_pose', 'run_command' if direct else 'run_stage')
    if not all(callable(getattr(controller, name, None)) for name in required):
        raise ValueError('controller must own pose, feedback, and grip stages')
    # Executor timeouts must also reach a pose move outside the grip cycle.
    stop = getattr(controller, 'stop', None)
    backend = controller.run_command if direct else OnboardCommandCycle(controller.run_stage)
    grip = OnboardGrip(backend,
                       cancel_event=stop if isinstance(stop, threading.Event) else None,
                       require_frame=getattr(controller, 'needs_task_frame', True) is not False)
    return ThreadedArm(controller.move_pose, grip_fn=grip,
                       read_fn=controller.read_pose, servo_angles=initial_angles)
