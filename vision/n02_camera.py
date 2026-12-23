"""Publish fixed-camera marker telemetry and optionally calibrated shelf stock."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from vision.n02_publisher import MARKERS, make_sender, observation
from vision.shelf_inventory import PRODUCTS, SHELVES


SHELF_MARKER_TOPIC = 'vision/markers/N02/shelves'
SLOT_SHELF = {slot: shelf for shelf, slots in SHELVES.items() for slot in slots}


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


def shelf_observation(markers, frame):
    """Report only observed slot IDs. Keep duplicate hits and the product frame timestamp."""
    ids = sorted(marker.id for marker in markers if marker.id in SLOT_SHELF)
    online = frame['online'] and len(ids) <= 64
    return dict(captured_at=frame['captured_at'], online=online, ids=ids if online else [])


def preview_frame(image, markers):
    """Send a reduced copy over foreground SSH. Marker measurements use the original."""
    import base64
    import cv2
    import numpy as np

    height, width = image.shape[:2]
    scale = min(800 / width, 450 / height)
    w, h = round(width * scale), round(height * scale)
    left, top = (800 - w) // 2, (450 - h) // 2
    preview = np.zeros((450, 800, 3), dtype=np.uint8)
    preview[top:top+h, left:left+w] = cv2.resize(image, (w, h), interpolation=cv2.INTER_AREA)
    for marker in markers:
        shelf = SLOT_SHELF.get(marker.id)
        if shelf:
            label, color, background = '%s ID %d' % (shelf, marker.id), (255, 204, 65), (65, 38, 13)
        elif marker.id in PRODUCTS:
            label, color, background = 'ID %d' % marker.id, (35, 250, 150), (30, 49, 34)
        else:
            continue
        points = np.asarray(marker.corners).reshape(4, 2) * scale + [left, top]
        corners = np.rint(points).astype(np.int32)
        cv2.polylines(preview, [corners], True, color, 2, cv2.LINE_AA)
        size = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, .53, 2)[0][0] + 10
        x, y = corners.min(axis=0)
        x, y = max(0, min(int(x), 799-size)), max(24, min(int(y), 449))
        cv2.rectangle(preview, (x, y-24), (x+size, y), background, -1)
        cv2.putText(preview, label, (x+5, y-6), cv2.FONT_HERSHEY_SIMPLEX,
                    .53, color, 2, cv2.LINE_AA)
    ok, buf = cv2.imencode('.jpg', preview, [cv2.IMWRITE_JPEG_QUALITY, 72])
    if not ok:
        raise RuntimeError('N02 preview JPEG encoding failed')
    sys.stdout.buffer.write(b'N02 PREVIEW ' + base64.b64encode(buf) + b'\n')
    sys.stdout.buffer.flush()


def camera_device(root=Path('/sys/class/video4linux'), *, preview=False):
    devices = []
    for node in root.glob('video*'):
        try:
            label = (node / 'name').read_text().strip().lower()
            if (node / 'index').read_text().strip() != '0':
                continue
            if 'c270' in label or '046d:0825' in label or (preview and 'c720' in label):
                devices.append('/dev/' + node.name)
        except OSError:
            continue
    if len(devices) != 1:
        models = 'C270/C720' if preview else 'C270'
        raise RuntimeError('Expected one Logitech %s capture device, found %d. '
                           'Check ls -l /dev/v4l/by-id/ on Pi.' % (models, len(devices)))
    return devices[0]


def camera_source(device, index, *, windows, preview=False):
    if index is not None and (type(index) is not int or not 0 <= index <= 99):
        raise ValueError('--camera-index must be between 0 and 99')
    if windows:
        if device is not None or index is None:
            raise ValueError('Windows camera capture requires an explicit --camera-index')
        return index, 'camera%d' % index
    source = str(Path(device).resolve()) if device else (
        '/dev/video%d' % index if index is not None else camera_device(preview=preview))
    if not source.startswith('/dev/video') or not Path(source).name[5:].isdigit():
        raise ValueError('--device must identify a V4L2 capture device')
    return source, Path(source).name


@contextmanager
def camera_lock(path, *, windows):
    """Serialize publishers that own the same camera or the legacy N02 feed."""
    if windows:
        import msvcrt

        with path.open('a+b') as handle:
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError('A publisher for this camera is already running') from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    with path.open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('A publisher for this camera is already running') from None
        yield


def capture(cap, send, clock=time.time, *, inventory=None, send_inventory=None, feeds=(), products=False,
            preview=False, send_shelves=None):
    from agv.perception.aruco import detect
    # Keep the original one-shelf API for callers passing an inventory/sender pair.
    if inventory is not None:
        feeds = ((inventory, send_inventory), *feeds)
    if products and feeds:
        raise ValueError('product counting cannot publish shelf inventory')
    if preview and not products:
        raise ValueError('preview requires product counting')
    if send_shelves is not None and not preview:
        raise ValueError('shelf marker observations require product preview')
    n02 = next((shelf for shelf, _ in feeds if shelf.shelf_id == 'N02'), None)
    label = ','.join(shelf.shelf_id for shelf, _ in feeds) or 'N02'
    # Drain continuously. A second preview between observations never triggers an extra MQTT send.
    start = due = next_preview = time.monotonic()
    frames = 0
    while True:
        if not cap.grab():
            raise RuntimeError('USB camera frame unavailable')
        now = time.monotonic()
        frames += 1
        if now < due and (not preview or now < next_preview):
            continue
        captured = clock()
        ok, image = cap.retrieve()
        if not ok or image is None:
            raise RuntimeError('USB camera image decode failed')
        markers = detect(image)
        legacy = n02.telemetry_markers(markers) if n02 is not None and len(feeds) > 1 else markers
        if products:
            legacy = [m for m in markers if m.id in PRODUCTS]
        if preview and now >= next_preview:
            preview_frame(image, markers)
            next_preview = now + .5
        if now < due:
            continue
        elapsed = now - start
        fps = round(frames / elapsed, 1) if elapsed >= 0.5 else None
        start, due, frames = now, now + 1, 0
        frame = observation(dict(online=True, age_s=0, fps=fps, markers=marker_telemetry(legacy)), captured)
        if products:
            frame['mode'] = 'products'
        published = True
        for shelf, publish in feeds:
            stock = shelf.observe(image, markers, captured)
            if time.monotonic() - now > 3:
                stock = shelf.unknown(clock())
            try:
                publish(json.dumps(stock, allow_nan=False).encode('utf-8'))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                published = False
                shelf.reset()
                print('%s inventory: MQTT publication failed; waiting for fresh frames' % shelf.shelf_id, flush=True)
        if time.monotonic() - now > 3:
            frame = observation(None, clock())
        if send is not None:
            try:
                send(json.dumps(frame, allow_nan=False).encode('utf-8'))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                if not feeds:
                    raise
                published = False
                print('Marker telemetry: MQTT publication failed', flush=True)
        # A closed SSH output pipe also stops the foreground process.
        status = 'retrying' if not published else 'published' if frame['online'] else 'stale'
        detail = ''
        if preview:
            # The original N02 product payload always goes first. A missing secondary
            # subscription must never affect the existing product counter.
            shelves = shelf_observation(markers, frame)
            if send_shelves is not None:
                try:
                    send_shelves(json.dumps(shelves, allow_nan=False).encode('utf-8'))
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                    print('Shelf marker MQTT publication failed', flush=True)
            slots = ' '.join(map(str, shelves['ids'])) or '-'
            detail = ' | shelf_ids ' + (slots if shelves['online'] else 'unknown')
            ids = [m['id'] for m in frame['markers']]
            detail += ' | counts ' + ' '.join(str(ids.count(mid)) for mid in PRODUCTS)
        print('%s %dx%d | %s | %d markers%s' % (
            label, image.shape[1], image.shape[0], status,
            len(markers) if feeds else len(frame['markers']), detail), flush=True)


def save_reference(cap, path):
    """An operator-requested local known-empty calibration image, not a stream."""
    from vision.shelf_inventory import save_calibration_image
    if path.exists():
        raise ValueError('Reference image already exists')
    for _ in range(30):
        if not cap.grab():
            raise RuntimeError('Camera frame unavailable')
    ok, image = cap.retrieve()
    if not ok or image is None or not save_calibration_image(path, image):
        raise RuntimeError('Could not save calibration image')
    print('Reference image saved locally: %dx%d' % (image.shape[1], image.shape[0]), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--start', action='store_true')
    mode.add_argument('--reference-out', type=Path, help='save one operator-confirmed empty reference image locally')
    parser.add_argument('--products', action='store_true', help='count product markers without publishing inventory')
    parser.add_argument('--preview', action='store_true', help='stream JPEG over stdout in --products mode')
    parser.add_argument('--inventory-config', type=Path, action='append', default=[],
                        help='calibrated JSON for one shelf; repeat for shelves in the same camera image')
    camera = parser.add_mutually_exclusive_group()
    camera.add_argument('--device', help='explicit V4L2 device path (otherwise detect the C270 on Linux)')
    camera.add_argument('--camera-index', type=int, help='explicit USB camera index on Windows or Linux')
    parser.add_argument('--windows-backend', choices=('dshow', 'msmf'), default='dshow',
                        help='Windows OpenCV capture backend')
    parser.add_argument('--mqtt-settings', type=Path, help='explicit MQTT settings for a PC USB camera')
    parser.add_argument('--mqtt-host')
    parser.add_argument('--mqtt-port', type=int)
    parser.add_argument('--clock-base', type=float, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.preview and not args.products:
        parser.error('--preview requires --products')
    if args.products and (args.reference_out or args.inventory_config):
        parser.error('--products cannot be combined with --reference-out or --inventory-config')
    if args.reference_out and args.inventory_config:
        parser.error('--reference-out and --inventory-config are separate modes')
    import cv2
    windows = sys.platform == 'win32'
    try:
        device, lock_name = camera_source(args.device, args.camera_index, windows=windows, preview=args.preview)
    except ValueError as exc:
        parser.error(str(exc))
    backend = cv2.CAP_V4L2
    if windows:
        backend = cv2.CAP_DSHOW if args.windows_backend == 'dshow' else cv2.CAP_MSMF
    shelves = {}
    if args.inventory_config:
        from vision.shelf_inventory import load_camera_shelves
        shelves = load_camera_shelves(args.inventory_config)
    first = next(iter(shelves.values()), None)
    legacy = not shelves or 'N02' in shelves
    send, send_shelves, feeds = None, None, []
    if args.start:
        settings = dict(os.environ)
        if args.mqtt_settings is not None:
            from dotenv import dotenv_values

            settings.update({key: value for key, value in
                             dotenv_values(args.mqtt_settings.resolve(strict=True), interpolate=False).items()
                             if value is not None})
        host = args.mqtt_host or settings.get('MQTT_HOST', '127.0.0.1')
        try:
            port = args.mqtt_port if args.mqtt_port is not None else int(settings.get('MQTT_PORT', '1883'))
        except ValueError:
            parser.error('Invalid broker port')
        if not 1 <= port <= 65535:
            parser.error('Invalid broker port')
        connection = dict(host=host, username=settings.get('MQTT_USERNAME'),
                          password=settings.get('MQTT_PASSWORD'), tls_ca=settings.get('MQTT_TLS_CA'))
        if legacy:
            send = make_sender(port, **connection)
        if args.preview:
            send_shelves = make_sender(port, topic=SHELF_MARKER_TOPIC, **connection)
        for name, shelf in shelves.items():
            feeds.append((shelf, make_sender(port, topic='vision/shelf/' + name, **connection)))
    clock = time.time if args.clock_base is None else lambda: args.clock_base + time.monotonic()
    # Protect the capture device. The original N02 lock also prevents a race
    # with a marker-only sender from an older installation.
    lock_dir = Path(tempfile.gettempdir()) if windows else Path(os.environ.get('XDG_RUNTIME_DIR') or Path.home())
    locks = [lock_dir / ('.agv-shelf-' + lock_name + '.lock')]
    if legacy:
        locks.append(lock_dir / '.n02-camera.lock')
    with ExitStack() as stack:
        for lock in locks:
            stack.enter_context(camera_lock(lock, windows=windows))
        print('%s USB camera: %s' % (','.join(shelves) or 'N02', device), flush=True)
        cap = cv2.VideoCapture(device, backend)
        try:
            if not cap.isOpened():
                raise RuntimeError('USB camera unavailable: check camera permissions and other users')
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, first.width if first else 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, first.height if first else 720)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if args.reference_out:
                save_reference(cap, args.reference_out)
            else:
                capture(cap, send, clock, feeds=feeds, products=args.products, preview=args.preview,
                        send_shelves=send_shelves)
        finally:
            cap.release()
            for shelf, publish in feeds:
                try:
                    publish(json.dumps(shelf.unknown(clock()), allow_nan=False).encode('utf-8'))
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    pass
            if send is not None:
                offline = observation(None, clock())
                for publish, payload in ((send, offline), (send_shelves, shelf_observation([], offline))):
                    if publish is not None:
                        try:
                            publish(json.dumps(payload).encode('utf-8'))
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                            pass


if __name__ == '__main__':
    main()
