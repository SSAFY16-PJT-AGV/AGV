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
    from physical_supervision_input_20261202.servo_init_controller import SDKAdapter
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


def main(argv=None):
    raise RuntimeError('Physical controller disabled pending measured calibration and supervised checks')


if __name__ == '__main__':
    import sys
    sys.exit(main())
