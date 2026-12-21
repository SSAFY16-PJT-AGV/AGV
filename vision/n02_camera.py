"""Publish fixed-camera marker telemetry and optionally calibrated shelf stock."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import time

from vision.n02_publisher import MARKERS, make_sender, observation


def shortest_side(corners):
    import numpy as np
    points = np.asarray(corners, dtype=float).reshape(4, 2)
    return float(np.linalg.norm(points - np.roll(points, 1, axis=0), axis=1).min())


def detect_markers(image):
    from agv.perception.aruco import detect
    return marker_telemetry(detect(image))


def marker_telemetry(markers):
    return [dict(id=m.id, px=shortest_side(m.corners))
            for m in markers if m.id in MARKERS]


def camera_device(root=Path('/sys/class/video4linux')):
    devices = []
    for node in root.glob('video*'):
        try:
            label = (node / 'name').read_text().strip().lower()
            if (node / 'index').read_text().strip() != '0':
                continue
            if 'c270' in label or '046d:0825' in label:
                devices.append('/dev/' + node.name)
        except OSError:
            continue
    if len(devices) != 1:
        raise RuntimeError('Expected one Logitech C270 capture device, found %d. '
                           'Check ls -l /dev/v4l/by-id/ on Pi.' % len(devices))
    return devices[0]


def capture(cap, send, clock=time.time, *, inventory=None, send_inventory=None):
    from agv.perception.aruco import detect
    # Continuously drain the camera. Only decode the newest frame each second.
    start = due = time.monotonic()
    frames = 0
    while True:
        if not cap.grab():
            raise RuntimeError('C270 frame unavailable')
        now = time.monotonic()
        frames += 1
        if now < due:
            continue
        captured = clock()
        ok, image = cap.retrieve()
        if not ok or image is None:
            raise RuntimeError('C270 image decode failed')
        elapsed = now - start
        fps = round(frames / elapsed, 1) if elapsed >= 0.5 else None
        start, due, frames = now, now + 1, 0
        markers = detect(image)
        frame = observation(dict(online=True, age_s=0, fps=fps, markers=marker_telemetry(markers)), captured)
        published = True
        if inventory is not None:
            stock = inventory.observe(image, markers, captured)
            if time.monotonic() - now > 3:
                stock = inventory.unknown(clock())
            try:
                send_inventory(json.dumps(stock, allow_nan=False).encode('utf-8'))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                published = False
                inventory.reset()
                print('Shelf inventory: MQTT publication failed; waiting for fresh frames', flush=True)
        if time.monotonic() - now > 3:
            frame = observation(None, clock())
        if send is not None:
            try:
                send(json.dumps(frame, allow_nan=False).encode('utf-8'))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                if inventory is None:
                    raise
                published = False
                print('Marker telemetry: MQTT publication failed', flush=True)
        # A closed SSH output pipe also stops the foreground process.
        status = 'retrying' if not published else 'published' if frame['online'] else 'stale'
        print('%s %dx%d | %s | %d markers' % (
            inventory.shelf_id if inventory is not None else 'N02',
            image.shape[1], image.shape[0], status,
            len(markers) if inventory is not None else len(frame['markers'])), flush=True)


def save_reference(cap, path):
    """An operator-requested local known-empty calibration image, not a stream."""
    import cv2
    if path.exists():
        raise ValueError('Reference image already exists')
    for _ in range(30):
        if not cap.grab():
            raise RuntimeError('Camera frame unavailable')
    ok, image = cap.retrieve()
    if not ok or image is None or not cv2.imwrite(str(path), image):
        raise RuntimeError('Could not save calibration image')
    print('Reference image saved locally: %dx%d' % (image.shape[1], image.shape[0]), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--start', action='store_true')
    mode.add_argument('--reference-out', type=Path, help='save one operator-confirmed empty reference image locally')
    parser.add_argument('--inventory-config', type=Path, help='calibrated fixed-camera shelf JSON')
    parser.add_argument('--device', help='explicit V4L2 device path (otherwise detect the C270)')
    parser.add_argument('--mqtt-host', default=os.getenv('MQTT_HOST', '127.0.0.1'))
    parser.add_argument('--mqtt-port', type=int, default=os.getenv('MQTT_PORT', '1883'))
    parser.add_argument('--clock-base', type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.mqtt_port <= 65535:
        parser.error('Invalid broker port')
    if args.reference_out and args.inventory_config:
        parser.error('--reference-out and --inventory-config are separate modes')
    import cv2
    import fcntl
    device = str(Path(args.device).resolve()) if args.device else camera_device()
    if not device.startswith('/dev/video'):
        parser.error('--device must identify a V4L2 capture device')
    inventory = None
    if args.inventory_config is not None:
        from vision.shelf_inventory import ShelfInventory
        inventory = ShelfInventory.load(args.inventory_config)
    send = send_inventory = None
    if args.start:
        connection = dict(host=args.mqtt_host, username=os.getenv('MQTT_USERNAME'),
                          password=os.getenv('MQTT_PASSWORD'), tls_ca=os.getenv('MQTT_TLS_CA'))
        if inventory is None or inventory.shelf_id == 'N02':
            send = make_sender(args.mqtt_port, **connection)
        if inventory is not None:
            send_inventory = make_sender(args.mqtt_port, topic='vision/shelf/' + inventory.shelf_id,
                                         **connection)
    clock = time.time if args.clock_base is None else lambda: args.clock_base + time.monotonic()
    # Protect the capture device. The original N02 lock also prevents a race
    # with a marker-only sender from an older installation.
    lock_dir = Path(os.environ.get('XDG_RUNTIME_DIR') or Path.home())
    locks = [lock_dir / ('.agv-shelf-' + Path(device).name + '.lock')]
    if inventory is None or inventory.shelf_id == 'N02':
        locks.append(lock_dir / '.n02-camera.lock')
    with ExitStack() as stack:
        for lock in locks:
            handle = stack.enter_context(lock.open('a'))
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('A publisher for this camera is already running')
        print('%s C270: %s' % (inventory.shelf_id if inventory else 'N02', device), flush=True)
        cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        try:
            if not cap.isOpened():
                raise RuntimeError('C270 unavailable: check camera permissions and other users')
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, inventory.width if inventory else 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, inventory.height if inventory else 720)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if args.reference_out:
                save_reference(cap, args.reference_out)
            else:
                capture(cap, send, clock, inventory=inventory, send_inventory=send_inventory)
        finally:
            cap.release()
            try:
                if send_inventory is not None:
                    send_inventory(json.dumps(inventory.unknown(clock()), allow_nan=False).encode('utf-8'))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
            try:
                if send is not None:
                    send(json.dumps(observation(None, clock())).encode('utf-8'))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass


if __name__ == '__main__':
    main()
