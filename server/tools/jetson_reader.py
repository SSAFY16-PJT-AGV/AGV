# -*- coding: utf-8 -*-
"""Sent over SSH to the existing Jetson AGV checkout. Python 3.6, no writes."""
import json
import signal
import sys

COLORS = ('orange', 'blue', 'red', 'purple', 'green', 'yellow', 'pink', 'skyblue')


def patch_outline(image, color, cfg):
    """Normalized convex outline only. The camera frame stays on the Jetson."""
    import cv2
    import numpy as np
    pc = cfg['patch']
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    h, w = hsv.shape[:2]
    mask = np.zeros((h, w), np.uint8)
    for low, high in pc['colors'][color]:
        mask |= cv2.inRange(hsv, (low, pc['s_min'], pc['v_min']), (high, 255, 255))
    # A black crossing separates the coloured square into several components.
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    parts = [c for c in contours if cv2.contourArea(c) > w * h * 0.003]
    if not parts:
        return []
    hull = cv2.convexHull(np.concatenate(parts))
    if cv2.contourArea(hull) < w * h * .05:
        return []
    poly = cv2.approxPolyDP(hull, max(1., min(w, h) * .006), True)
    if not 3 <= len(poly) <= 32:
        return []
    return [[int(round(1000. * x / (w - 1))), int(round(1000. * y / (h - 1)))]
            for x, y in poly.reshape(-1, 2)]


def read_patch(image, analyze, tracker, cfg, measure=False):
    analysis = analyze(image, cfg)
    tracker.update(analysis)
    color = tracker.active if tracker.active in COLORS else None
    line = bool(analysis.rows[analysis.ctrl_idx][1])
    # Reject an ambiguous split between multiple patch colors.
    strong = [k for k, weight in analysis.patch_fracs.items()
              if weight >= cfg['patch']['on_frac']]
    if len(strong) > 1 or (strong and color != strong[0]):
        color = None
    # PatchTracker holds the last color for several frames to debounce
    # navigation events. An observation needs evidence in this frame.
    if color is not None:
        weight = analysis.patch_fracs.get(color, 0.0)
        if weight <= 0 or weight < cfg['patch']['off_frac']:
            color = None
    report = dict(color=color, line=line)
    if measure and color is not None and color in cfg['patch']['colors']:
        report['outline'] = patch_outline(image, color, cfg)
    return report


def main():
    from agv.hw import open_camera
    from agv.linecam import DEFAULT_CONFIG, PatchTracker, analyze
    try:
        from agv.robotcfg import resolve
    except ImportError:
        from agv.linecam import merge_config
        with open('agv/config/explore.json', encoding='utf-8') as stream:
            cfg = merge_config(DEFAULT_CONFIG, json.load(stream))
    else:
        cfg = resolve(defaults=DEFAULT_CONFIG).cfg
    saved = (cfg.get('arm', {}).get('servo_angles') or {}).get('5')
    current = None
    # Read only the camera tilt on this robot. Never apply a pose or set torque.
    signal.alarm(15)
    try:
        from agv.arm import read_pose
        current = read_pose(('5',)).get('5')
    except (OSError, RuntimeError, ImportError, ValueError, TypeError, AttributeError):
        pass
    print('AGV_TILT ' + json.dumps([current, saved]), flush=True)
    tracker = PatchTracker(cfg)
    # Release the camera process even if a native GStreamer read blocks.
    signal.alarm(25)
    camera = open_camera('gst', cfg['camera'])
    try:
        print('AGV_READY', flush=True)
        while True:
            signal.alarm(15)
            request = sys.stdin.buffer.readline(8)
            if request not in (b'NEXT\n', b'RANGE\n'):
                break
            signal.alarm(10)
            frame = camera.read()
            if frame is None:
                raise RuntimeError('Jetson camera returned no frame')
            report = read_patch(frame, analyze, tracker, cfg, request == b'RANGE\n')
            print('AGV_PATCH ' + json.dumps(report), flush=True)
    finally:
        camera.close()
        signal.alarm(0)


if __name__ == '__main__':
    main()
