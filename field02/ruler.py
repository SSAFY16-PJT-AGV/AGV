"""Read one stationary ground reference, then let the normal patch observer take over."""
import json
import os
import time
from pathlib import Path

from .probe import STATE


# Jetson 3.6. This prelude never writes to the robot. It closes the camera
# before starting the original unmodified 320 x 240 tracking pipeline.
PRELUDE = r"""
def ground_reference():
    import cv2, sys, signal, json
    from agv.hw import open_camera
    from agv.linecam import analyze
    from agv.robotcfg import resolve
    from agv.arm import read_pose
    signal.alarm(45)
    try:
        cfg = resolve(robot='physical-2').cfg
        c = cfg['camera']
        angles = read_pose(('1','5'))
        cam = open_camera('gst', dict(c, width=c['capture_width'], height=c['capture_height']))
        try:
            for _ in range(5):
                image = cam.read()
            if image is None or image.shape[:2] != (720, 1280):
                raise ValueError('Expected a 1280 x 720 stationary reference')
            small = cv2.resize(image, (c['width'],c['height']), interpolation=cv2.INTER_AREA)
            result = analyze(small,cfg)
            y = result.rows[result.ctrl_idx][0]
            ok, jpg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY,96])
            if not ok:
                raise ValueError('Reference encoding failed')
            header = dict(size=int(jpg.size), row=int(y), height=c['height'], angles=angles,
                          yellow=float(result.patch_fracs['yellow']))
        finally:
            cam.close()
        print('AGV_RULER ' + json.dumps(header),flush=True)
        sys.stdout.buffer.write(jpg.tobytes())
        sys.stdout.buffer.flush()
    finally:
        signal.alarm(0)
ground_reference()
"""


def save_reference(stream, receive, folder=None):
    import cv2
    import numpy as np

    header = json.loads(receive(stream, b'AGV_RULER '))
    n, row, height = (header.get(name) for name in ('size', 'row', 'height'))
    if (type(n) is not int or not 1 <= n <= 2_000_000 or height != 240
            or type(row) is not int or not 0 <= row < height):
        raise ValueError('보정 프레임의 크기와 판정선을 확인하세요.')
    raw = stream.read(n)
    if len(raw) != n or not raw.startswith(b'\xff\xd8'):
        raise ValueError('불완전한 보정 사진입니다.')
    picture = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if picture is None or picture.shape[:2] != (720, 1280):
        raise ValueError('보정 사진의 해상도가 다릅니다.')
    control_row = round((row + .5) * picture.shape[0] / height - .5)
    directory = Path(folder or STATE) / ('ground-%d-%d' % (time.time_ns(), os.getpid()))
    directory.mkdir(parents=True, exist_ok=False)
    (directory / 'ground.jpg').write_bytes(raw)
    # As in agv.linecam.draw_debug, highlight the steering scanline. Preserve the original.
    cv2.line(picture, (0, control_row), (1279, control_row), (255, 120, 0), 1)
    ok, encoded = cv2.imencode('.png', picture)
    if not ok:
        raise ValueError('판정선 화면 생성 실패')
    (directory / 'guide.png').write_bytes(encoded.tobytes())
    header.update(control_row=control_row, motion=False, robot='physical-2')
    (directory / 'frame.json').write_text(json.dumps(header, allow_nan=False), encoding='utf8')
    return directory
