"""Stationary test in the on-board camera process, without a wheel/arm controller."""
import json
import time

from .link_probe import DIAGNOSTICS
from .probe import STATE


CHECK = r"""
def check_track_02(camera, cfg):
    import cv2
    from agv.linecam import PatchTracker, analyze
    from agv.arm import read_pose
    from agv.nav import NavMap
    signal.alarm(50)
    graph=NavMap.load('maps/mat_ssafy_v3.json')
    if cfg['robot']['id']!='physical-2' or graph.spur_parent('D06')!='N06':
        raise ValueError('Unexpected camera profile or map')
    diag=stats()
    samples=[]
    stamps=[]
    tracker=PatchTracker(cfg)
    pose=read_pose(('1','5'))
    for i in range(60):
        frame=camera.read()
        if frame is None or frame.shape[:2]!=(240,320):
            raise ValueError('Camera unavailable or wrong format')
        stamps.append(time.monotonic())
        an=analyze(frame,cfg)
        tracker.update(an)
        centers=an.rows[an.ctrl_idx][1]
        samples.append((round(an.patch_fracs['yellow'],4),tracker.active,
                        round(float(centers[0]),2) if len(centers)==1 else None))
    t=[x[2] for x in samples if x[2] is not None]
    ok,buf=cv2.imencode('.jpg',frame,[cv2.IMWRITE_JPEG_QUALITY,95])
    if not ok: raise ValueError('Encoding failed')
    summary=dict(size=int(buf.size),frames=len(stamps),hz=round(59./(stamps[-1]-stamps[0]),2),
                 max_gap_ms=round(max(b-a for a,b in zip(stamps,stamps[1:]))*1000.,1),
                 angle=pose,line_frames=len(t),line_range=[min(t),max(t)] if t else [],
                 initial_yellow=samples[0][0],active_yellow=sum(s[1]=='yellow' for s in samples),
                 control_y=int(an.rows[an.ctrl_idx][0]),motion=False,
                 geom=[cfg['geom']['ctrl_ahead_mm'],cfg['geom']['patch_ahead_mm']],
                 side=graph.spur_side_at('N06','f'),spur_mm=graph.spur_length('D06'))
    print('AGV_DIAG '+json.dumps(diag),flush=True)
    print('AGV_TRACK '+json.dumps(summary),flush=True)
    sys.stdout.buffer.write(buf.tobytes())
    sys.stdout.buffer.flush()
    signal.alarm(0)
"""


def with_check(source):
    return (DIAGNOSTICS + CHECK + '\n').encode('utf8') + source


def read_check(stream, receive):
    import cv2
    import numpy as np
    diagnostic = json.loads(receive(stream, b'AGV_DIAG '))
    report = json.loads(receive(stream, b'AGV_TRACK '))
    if (report.get('motion') is not False or report.get('frames') != 60 or
            type(report['size']) is not int or not 0 < report['size'] < 250000):
        raise ValueError('Invalid stationary sample')
    raw = stream.read(report['size'])
    picture = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if len(raw) != report['size'] or picture is None or picture.shape[:2] != (240,320):
        raise ValueError('Incomplete sample')
    path = STATE/('track-' + str(time.time_ns()))
    path.mkdir()
    (path/'track.jpg').write_bytes(raw)
    for name, data in [('track', report), ('link', diagnostic)]:
        (path/(name+'.json')).write_text(json.dumps(data,indent=2),encoding='utf8')
    print('2번 실물 카메라 정지 검사',report,flush=True)
