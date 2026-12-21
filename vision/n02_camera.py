"""Read the N02 C270 on the Pi. No image persistence or motor interfaces."""
import argparse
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
    return [dict(id=m.id, px=shortest_side(m.corners))
            for m in detect(image) if m.id in MARKERS]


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


def capture(cap, send, clock=time.time):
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
        markers = detect_markers(image)
        frame = observation(dict(online=True, age_s=0, fps=fps, markers=markers), captured)
        if time.monotonic() - now > 3:
            frame = observation(None, clock())
        send(json.dumps(frame, allow_nan=False).encode('utf-8'))
        # A closed SSH output pipe also stops the foreground process.
        print('N02 %dx%d | %s | %d markers' % (
            image.shape[1], image.shape[0], 'published' if frame['online'] else 'stale',
            len(frame['markers'])), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', action='store_true', required=True)
    parser.add_argument('--mqtt-port', type=int, default=1883)
    parser.add_argument('--clock-base', type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.mqtt_port <= 65535:
        parser.error('Invalid broker port')
    import cv2
    import fcntl
    device = camera_device()
    send = make_sender(args.mqtt_port)
    clock = time.time if args.clock_base is None else lambda: args.clock_base + time.monotonic()
    # Exclusive to this per-user N02 publisher. Do not disturb other camera services.
    lock = Path(os.environ.get('XDG_RUNTIME_DIR') or Path.home()) / '.n02-camera.lock'
    with lock.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('An N02 camera publisher is already running')
        print('N02 C270: ' + device, flush=True)
        cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        try:
            if not cap.isOpened():
                raise RuntimeError('C270 unavailable: check camera permissions and other users')
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            capture(cap, send, clock)
        finally:
            cap.release()
            try:
                send(json.dumps(observation(None, clock())).encode('utf-8'))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass


if __name__ == '__main__':
    main()
