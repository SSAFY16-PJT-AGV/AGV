"""Candidate lifecycle adapter for the injectable field server entry.

The physical entry is a candidate, not a validated stop or bus ownership
mechanism. A privileged process or pre-existing descriptor may evade a tty
exclusive-open check. This module does not start a server on import.
"""
import errno
import os

from .onboard_server_owner import OnboardServerOwner, SerializedSDK


def check_exclusive(open_probe, close_probe):
    try:
        fd = open_probe()
    except OSError as exc:
        if exc.errno == errno.EBUSY:
            return
        raise
    close_probe(fd)
    raise RuntimeError('second open succeeded; exclusive access not established')


class PhysicalPort:
    def __init__(self, port, fcntl, termios):
        self.port, self._fcntl, self._termios = port, fcntl, termios

    def close(self):
        if self.port.is_open:
            try:
                self._fcntl.ioctl(self.port.ser.fileno(), self._termios.TIOCNXCL)
            finally:
                self.port.closePort()


def open_physical_port(scs, device='/dev/ttyTHS1'):
    """Request tty exclusion; privileged or pre-existing opens can bypass it."""
    import fcntl
    import termios
    port = scs.PortHandler(device)
    locked = False
    try:
        if not port.setBaudRate(1000000):
            raise RuntimeError('servo port unavailable')
        fcntl.ioctl(port.ser.fileno(), termios.TIOCEXCL)
        locked = True
        return PhysicalPort(port, fcntl, termios)
    except BaseException:
        if port.is_open:
            try:
                if locked:
                    fcntl.ioctl(port.ser.fileno(), termios.TIOCNXCL)
            finally:
                port.closePort()
        raise


def _uncommissioned_owner():
    """Construct one controller; torque remains unchanged and is checked."""
    from SCSCtrl import scservo_sdk as scs
    from .servo_init_controller import SDKAdapter
    from .onboard_servo_stages import OnboardServoStages

    def build(port, stop):
        sdk = SerializedSDK(SDKAdapter(scs.PacketHandler(1), port.port))
        if sdk.verify_codec().get('ok') is not True:
            raise RuntimeError('servo codec unverified')
        return OnboardServoStages(sdk, stop)

    return OnboardServerOwner(lambda: open_physical_port(scs), build)


def run_server_with_owner(server_main, argv, owner):
    if not callable(server_main):
        raise ValueError('server entry required')
    with owner as controller:
        return server_main(argv, task_controller=controller)


def run_arc_server(argv, robot, calibration, observe_target, permitted, *, enabled=False):
    """Explicit deployment hook. The local site supplies evidence and a live permit."""
    if enabled is not True:
        raise RuntimeError('arc shelf motion is disabled')
    from .. import arm, explore, robotcfg
    from ..tools.teach_shelf import load_sdk
    from .arc_shelf import ArcShelfController
    from .field_owner import port_holders
    from .servo_init_controller import SDKAdapter

    robotcfg.check_id(robot)
    if (not callable(permitted) or not callable(observe_target) or
            not isinstance(calibration, dict) or calibration.get('robot') != robot or
            calibration.get('measured') is not True or permitted() is not True):
        raise ValueError('local measurements, live permission and observer required')
    args = list(argv)
    if any(a.split('=')[0] in ('--config', '--robot', '--mode', '--no-arm') for a in args):
        raise ValueError('robot and mode are selected by the arc server')
    args.extend(['--mode', 'serve', '--robot', robot, '--tasks'])
    scs = load_sdk()

    def open_bus():
        if port_holders(arm.DEVICE):
            raise RuntimeError('servo bus busy')
        return open_physical_port(scs, arm.DEVICE)

    def build(port, stop):
        expected = '/proc/%d/fd/%d' % (os.getpid(), port.port.ser.fileno())

        def live():
            return permitted() is True and port_holders(arm.DEVICE) == [expected]

        sdk = SerializedSDK(SDKAdapter(scs.PacketHandler(1), port.port))
        if not live() or sdk.verify_codec().get('ok') is not True:
            raise RuntimeError('servo ownership or codec unverified')
        return ArcShelfController(sdk, stop, robot, calibration, observe_target, permitted=live)

    return run_server_with_owner(explore.main, args, OnboardServerOwner(open_bus, build))


def run_carry_server(argv, carry_path, shelf_path, gripper_factory, evidence,
                     loaded_ok, permitted, calibration, *, enabled=False, servo_only=False):
    """Wire the taught routes to the physical-1 task server under one bus owner.

    The site must supply a commissioned gripper, independent evidence and a
    live payload monitor. This function does not itself start any arm motion.
    """
    import json
    if enabled is not True:
        raise RuntimeError('carry shelf motion is disabled')
    if (not isinstance(calibration, dict) or calibration.get('robot') != 'physical-1' or
            calibration.get('loaded_paths_verified') is not True or
            type(calibration.get('camera_min')) is not int or
            not 754 <= calibration['camera_min'] <= 758 or
            type(servo_only) is not bool or
            not all(callable(f) for f in (gripper_factory, permitted)) or
            (not servo_only and not all(callable(f) for f in (evidence, loaded_ok))) or
            permitted() is not True):
        raise ValueError('commissioned loaded path and site interfaces required')
    from .. import arm, explore
    from ..tools.teach_shelf import load_sdk
    from .carry_servo import CarryServoController
    from .field_owner import port_holders
    from .servo_init_controller import SDKAdapter
    with open(carry_path, encoding='utf-8') as f:
        carry = json.load(f)
    with open(shelf_path, encoding='utf-8') as f:
        shelves = json.load(f)
    route_allowed = verified_route_checker(carry, shelves, calibration.get('verified_routes'))
    args = list(argv)
    if any(a.split('=')[0] in ('--config', '--robot', '--mode', '--no-arm') for a in args):
        raise ValueError('robot and mode are selected by the carry server')
    args.extend(['--mode', 'serve', '--robot', 'physical-1', '--tasks'])
    scs = load_sdk()

    def open_bus():
        if port_holders(arm.DEVICE):
            raise RuntimeError('servo bus busy')
        return open_physical_port(scs, arm.DEVICE)

    def build(port, stop):
        expected = '/proc/%d/fd/%d' % (os.getpid(), port.port.ser.fileno())

        def bus_owned():
            return port_holders(arm.DEVICE) == [expected]

        def live():
            return permitted() is True and bus_owned()

        sdk = SerializedSDK(SDKAdapter(scs.PacketHandler(1), port.port))
        if not live() or sdk.verify_codec().get('ok') is not True:
            raise RuntimeError('servo ownership or codec unverified')
        gripper = gripper_factory(sdk, stop, live)
        bind_hold = getattr(gripper, 'bind_hold_permit', None)
        if callable(bind_hold):
            bind_hold(bus_owned)
        return CarryServoController(sdk, stop, carry, shelves, gripper, evidence,
                                    loaded_ok, live, calibration['camera_min'],
                                    route_allowed=route_allowed, hold_permitted=bus_owned,
                                    servo_only=servo_only)

    return run_server_with_owner(explore.main, args, OnboardServerOwner(open_bus, build))


def verified_route_checker(carry, shelves, verified_routes):
    """Bind each operator-verified route to its exact stored endpoints."""
    from copy import deepcopy
    from .carry_paths import plan
    if not isinstance(verified_routes, list) or not verified_routes:
        raise ValueError('per-slot verified route records are required')
    records = deepcopy(verified_routes)
    for record in records:
        if (not isinstance(record, dict) or record.get('op') not in ('pick', 'place') or
                not isinstance(record.get('item'), str) or not record['item'] or
                type(record.get('slot')) is not int or not isinstance(record.get('shelf'), str)):
            raise ValueError('invalid verified route record')
        route = plan(carry, shelves, record['shelf'], record['slot'], 'to_grasp')
        if record.get('carry') != route['start'] or record.get('grasp') != route['end']:
            raise ValueError('verified route endpoints do not match current pose files')

    def allowed(cmd):
        return any(cmd.get('op') == r['op'] and cmd.get('item') == r['item'] and
                   cmd.get('shelf') == r['shelf'] and
                   cmd.get('slot') == r['slot'] for r in records)
    return allowed


def run_profiled_carry_server(argv, carry_path, shelf_path, profiles, evidence,
                              loaded_ok, permitted, calibration, *, enabled=False):
    """Use the shared servo owner and a locally configured axis-4 controller."""
    from .carry_gripper import CarryGripper, validate_profiles
    validate_profiles(profiles)

    def make_gripper(sdk, stop, live):
        return CarryGripper(sdk, stop, live, profiles)

    return run_carry_server(argv, carry_path, shelf_path, make_gripper, evidence,
                            loaded_ok, permitted, calibration, enabled=enabled)


def run_autonomous_carry_server(argv, carry_path, shelf_path, profiles, calibration,
                                *, permitted=None, enabled=False):
    """Run taught tasks from servo feedback without image or operator prompts."""
    from .carry_gripper import CarryGripper, validate_profiles
    validate_profiles(profiles)
    if permitted is None:
        permitted = lambda: True

    def make_gripper(sdk, stop, live):
        return CarryGripper(sdk, stop, live, profiles)

    return run_carry_server(argv, carry_path, shelf_path, make_gripper, None, None,
                            permitted, calibration, enabled=enabled, servo_only=True)


def main(argv=None):
    raise RuntimeError('Physical controller disabled pending measured calibration and supervised checks')


if __name__ == '__main__':
    import sys
    sys.exit(main())
