"""Attended physical-1 N02 slot 2. The default operation is a read-only check.

The caller supplies a short-lived local monotonic deadline after verifying the
empty gripper and clear path. Camera freshness cannot establish clearance.
No wheel, gripper, camera-angle, torque, MQTT or homing commands are issued here.
"""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import threading
from time import monotonic, sleep

from .. import arm, motordrv
from . import teach_shelf


ROOT = Path('/workspace')
PROC = Path('/proc')
TAUGHT = (484, 356, 499, 466, 760)
CHANNELS = (0, 1, 2, 3, 8, 9, 10, 11, 12, 13)


def _site():
    module = Path(arm.__file__).resolve()
    trial = module.parents[1]
    if (module != trial / 'agv/arm.py' or trial.name != 'trial' or
            not trial.parent.name.startswith('shelfrun') or
            trial.parent.parent != ROOT / 'AGV-preflight-physical-1' or
            arm.DEVICE != '/dev/ttyTHS1'):
        raise RuntimeError('unexpected device or physical-1 trial')
    site = ROOT / 'AGV-shelf-teaching-physical-1'
    data = json.loads((site/'agv/config/robots/physical-1/arc_shelf.json').read_bytes())
    if (not isinstance(data, dict) or data.get('robot') != 'physical-1' or
            data.get('format') != teach_shelf.FORMAT or not isinstance(data.get('records'), list)):
        raise RuntimeError('unexpected physical-1 calibration')
    latest = None
    for row in data['records']:
        teach_shelf.validate_record(row)
        if (row['shelf'], row['slot'], row['action']) == ('N02', 2, 'grasp'):
            latest = tuple(row['ticks'][key] for key in '12345')
    if latest != TAUGHT:
        raise RuntimeError('missing or changed N02 slot 2 grasp')
    return latest[:3], (ROOT/'STOP', site/'STOP', trial/'STOP')


def _check_users(own_devices=False):
    """Scan once before opening devices, then monitor other users off the servo loop."""
    for process in PROC.iterdir():
        if not process.name.isdigit():
            continue
        try:
            if int(process.name) != os.getpid():
                args = (process/'cmdline').read_bytes().split(b'\0')
                if any(a == b'agv.explore' or a.endswith(b'/explore.py') or
                       a == b'explore.py' for a in args):
                    raise RuntimeError('active drive receiver')
            elif own_devices:
                continue
            for fd in (process/'fd').iterdir():
                try:
                    device = os.readlink(str(fd))
                except FileNotFoundError:
                    continue
                if device in (arm.DEVICE, '/dev/i2c-1') or device.startswith('/dev/video'):
                    raise RuntimeError('device in use: ' + device)
        except FileNotFoundError:
            continue  # an unrelated process exited during enumeration


def _wheels_off(bus):
    for channel in CHANNELS:
        base = 6 + 4 * channel
        values = tuple(bus.read_byte_data(0x60, base+k) for k in range(4))
        if (not all(type(v) is int for v in values) or
                values not in ((0, 0, 0, 0), (0, 0, 0, 16))):
            return False
    return True


@contextmanager
def _camera():
    """Fresh images and an independent device-owner check. No frames are saved."""
    import cv2
    from ..hw import gst_pipeline

    ready, stop = threading.Event(), threading.Event()
    failed = []
    last = [None]

    def monitor():
        camera = None
        try:
            pipeline = gst_pipeline(dict(width=1280, height=720, lock_exposure=False))
            camera = cv2.VideoCapture(pipeline, cv2.CAP_GSTREAMER)
            if not camera.isOpened():
                raise RuntimeError('camera unavailable')
            for _ in range(28):
                if stop.is_set() or not camera.grab():
                    raise RuntimeError('camera warmup interrupted')
            next_scan, previous = 0., None
            while not stop.is_set():
                if monotonic() >= next_scan:
                    _check_users(own_devices=True)
                    next_scan = monotonic() + .20
                start = monotonic()
                ok, image = camera.read()
                if not ok or image is None or monotonic() - start >= .30:
                    raise RuntimeError('missing or delayed camera frame')
                gray = cv2.cvtColor(cv2.resize(image, (320, 180)), cv2.COLOR_BGR2GRAY)
                if not 8 < gray.mean() < 247 or gray.std() <= 6:
                    raise RuntimeError('unusable view')
                current = gray.tobytes()
                if previous is not None and current != previous:
                    last[0] = start
                    ready.set()
                previous = current
        except Exception as exc:
            failed.append(str(exc))
        finally:
            stop.set()
            ready.set()
            if camera is not None:
                camera.release()

    def fresh():
        stamp = last[0]
        return not stop.is_set() and stamp is not None and 0 <= monotonic()-stamp < .30

    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        if not ready.wait(12.) or not fresh():
            raise RuntimeError(failed[0] if failed else 'camera not live')
        yield fresh
    finally:
        stop.set()
        thread.join(2.)
        if thread.is_alive():
            raise RuntimeError('camera shutdown unconfirmed')


def _start_samples():
    """Read all five axes including instantaneous speed in one owned session."""
    from ..task.servo_snapshot import read_snapshot
    _, stops = _site()
    _check_users()
    samples = []
    with closing(motordrv.open_bus(1)) as wheels:
        def check():
            if not _wheels_off(wheels) or any(p.exists() or p.is_symlink() for p in stops):
                raise RuntimeError('wheel output or stop during start check')
        check()
        with teach_shelf.read_bus() as (sdk, exclusive):
            for _ in range(4):
                if samples:
                    sleep(.03)
                check()
                rows = read_snapshot(sdk, exclusive, monotonic, monotonic() + .30)
                samples.append((monotonic(), rows))
            check()
    return samples


def preview(seconds=5.):
    """Estimate arm timing from stationary feedback. Never opens an execution path."""
    from ..task.arm_trajectory import assess_start
    from ..task.pose_timing import plan
    samples = _start_samples()
    start = assess_start(samples)
    timing = plan(samples[-1][1], TAUGHT, seconds)
    return tuple(dict(r, start=start[r['axis']]) for r in timing)


def run(execute=False, *, expires_at=None):
    """Return five-axis feedback. Only explicit True and a live permit enable motion."""
    if type(execute) is not bool or (execute and (
            type(expires_at) not in (int, float) or not 0 < expires_at-monotonic() <= 120)):
        raise ValueError('explicit local permit expiring within 120 seconds required')
    target, stops = _site()

    def valid():
        return (not any(p.exists() or p.is_symlink() for p in stops) and
                (not execute or monotonic() < expires_at))

    if not valid():
        raise RuntimeError('stopped or expired')
    _check_users()
    with closing(motordrv.open_bus(1)) as wheels:
        if not _wheels_off(wheels) or not valid():
            raise RuntimeError('wheel output, stop or expired permit')
        if not execute:
            with teach_shelf.read_bus() as bus:
                return teach_shelf.read_positions(*bus)

        from ..task.arm_trajectory import move_arm
        last = {}

        def record(event):
            last[event['action']] = event
            if event['action'] in ('hold', 'settled'):
                print('N02-2', event, flush=True)

        with _camera() as fresh, teach_shelf.read_bus() as bus:
            def permitted():
                try:
                    return (valid() and fresh() and _wheels_off(wheels) and
                            valid() and fresh())
                except OSError:
                    return False

            if not permitted():
                raise RuntimeError('motion permit unavailable after camera warmup')
            try:
                rows = move_arm(bus, target, permitted, record=record)
            except BaseException:
                print('N02-2 interrupted', last, flush=True)
                raise
            print('N02-2 confirmed', target, flush=True)
            return rows
