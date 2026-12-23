"""Candidate lifecycle for one injected server arm controller.

It does not enable torque, stop a moving servo, enforce serial-port ownership,
or make a blocked SDK call interruptible. The opener must provide exclusive
hardware ownership. This module has only been tested with fake devices.
"""
import threading
import time


class SerializedSDK:
    """Serialize each SDK transaction; does not claim exclusive device access."""
    def __init__(self, sdk):
        self._sdk = sdk
        self._bus_lock = threading.RLock()

    @property
    def recovery_required(self):
        with self._bus_lock:
            return self._sdk.recovery_required

    @recovery_required.setter
    def recovery_required(self, value):
        with self._bus_lock:
            self._sdk.recovery_required = value

    def verify_codec(self):
        with self._bus_lock:
            return self._sdk.verify_codec()

    def read_axis(self, axis, clock=None, deadline=None):
        with self._bus_lock:
            return self._sdk.read_axis(axis, clock, deadline)

    def write_word(self, axis, address, value, clock=None, deadline=None):
        with self._bus_lock:
            return self._sdk.write_word(axis, address, value, clock, deadline)


class OnboardServerOwner:
    def __init__(self, open_port, build_controller, shutdown_timeout=2.0):
        if not callable(open_port) or not callable(build_controller) or shutdown_timeout <= 0:
            raise ValueError('port opener, controller factory and timeout required')
        self._open_port = open_port
        self._build_controller = build_controller
        self._shutdown_timeout = shutdown_timeout
        self.stop = threading.Event()
        self._condition = threading.Condition()
        self._active = 0
        self._port = None
        self._controller = None
        self._closing = False

    def __enter__(self):
        with self._condition:
            if self._port is not None or self._closing:
                raise RuntimeError('owner already used')
            try:
                self._port = self._open_port()
                controller = self._build_controller(self._port, self.stop)
                controller._stationary()
                self._controller = controller
            except BaseException:
                self._closing = True
                self.stop.set()
                if self._port is not None:
                    self._port.close()
                    self._port = None
                raise
        return self

    def _call(self, name, *args):
        with self._condition:
            if self._closing or self._controller is None:
                raise RuntimeError('server controller unavailable')
            self._active += 1
        try:
            return getattr(self._controller, name)(*args)
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def read_pose(self):
        return self._call('read_pose')

    def move_pose(self, angles):
        return self._call('move_pose', angles)

    def run_stage(self, name, cmd, sample):
        return self._call('run_stage', name, cmd, sample)

    @property
    def direct_command(self):
        return self._controller is not None and callable(getattr(self._controller, 'run_command', None))

    def run_command(self, cmd, sample):
        return self._call('run_command', cmd, sample)

    @property
    def requires_task_permit(self):
        return self._controller is not None and getattr(self._controller, 'requires_task_permit', False) is True

    @property
    def direct_taught_tasks(self):
        return self._controller is not None and getattr(self._controller, 'direct_taught_tasks', False) is True

    @property
    def needs_task_frame(self):
        return self._controller is None or getattr(self._controller, 'needs_task_frame', True) is not False

    @property
    def task_verification(self):
        return getattr(self._controller, 'task_verification', None)

    def bind_task_permit(self, permit):
        return self._call('bind_task_permit', permit)

    def close(self):
        with self._condition:
            self._closing = True
            self.stop.set()
            deadline = time.monotonic() + self._shutdown_timeout
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('controller operation still active; port retained')
                self._condition.wait(remaining)
            if self._port is not None:
                self._port.close()
                self._port = None

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False
