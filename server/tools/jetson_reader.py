# -*- coding: utf-8 -*-
"""Sent over SSH to the existing Jetson AGV checkout. Python 3.6, no writes."""
import json
import signal
import sys

COLORS = ('orange', 'blue', 'red', 'purple', 'green', 'yellow', 'pink', 'skyblue')


def read_patch(image, analyze, tracker, cfg):
    analysis = analyze(image, cfg)
    tracker.update(analysis)
    color = tracker.active if tracker.active in COLORS else None
    line = bool(analysis.rows[analysis.ctrl_idx][1])
    # Reject an ambiguous split between multiple patch colors.
    strong = [k for k, weight in analysis.patch_fracs.items()
              if weight >= cfg['patch']['on_frac']]
    if len(strong) > 1 or (strong and color != strong[0]):
        color = None
    return dict(color=color, line=line)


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
            if sys.stdin.buffer.readline(8) != b'NEXT\n':
                break
            signal.alarm(10)
            frame = camera.read()
            if frame is None:
                raise RuntimeError('Jetson camera returned no frame')
            report = read_patch(frame, analyze, tracker, cfg)
            print('AGV_PATCH ' + json.dumps(report), flush=True)
    finally:
        camera.close()
        signal.alarm(0)


if __name__ == '__main__':
    main()
