"""One supervised E10 approach. Stop before the right bend leaves the camera.

The moving blue patch and the connected outgoing stripe are visual landmarks.
Neither a distance estimate nor the first sight of blue verifies axle position.
"""
import time

import cv2
import numpy as np

from agv.linecam import Follower, PatchTracker, analyze
from agv.nav import NavMap, Navigator
from agv.runner import StallGuard, STALL_DEFAULT
from agv.tools import drive_02

if __name__ != '__main__':
    from field02.approach import Limit, require
    from field02.floor_motion import floor_motion


def _blue_profile(cfg):
    # The verified Jetson release predates the PC visual-stop setting.
    # This single-use supervisor always enforces it for the observed blue patch.
    cfg=dict(cfg,patch=dict(cfg['patch']))
    cfg['patch'].setdefault('stop_on_exit',True)
    graph = NavMap.load(drive_02.MAP)
    e = graph.edges['E10']
    require(cfg['robot']['id'] == 'physical-2' and cfg['geom']['ctrl_ahead_mm'] == 278
            and cfg['patch']['length_mm'] == 150 and cfg['patch']['stop_on_exit'] is True
            and (e['from'], e['to'], e['dir'], e['len']) == ('N03', 'N02', 'f', 361.5)
            and not e['spur'] and graph.by_color.get('blue') == 'N02'
            and graph.by_color.get('red') == 'N03' and graph.spur_side_at('N02', 'f') == 'left',
            'wrong N02 profile or map')
    nav = Navigator(graph, start='N02', start_dir='f', stop_offset_mm=75., hold_at_end=True)
    nav.set_route(['N03', 'N02'])
    require(nav.where()['edge'] == 'E10' and nav.where()['dir'] == 'fwd'
            and nav.target == 'N02' and nav.allowed == {'E10'}, 'wrong N02 approach')
    # Only on the confirmed E10 segment. Under this illumination the N02
    # surface straddles hue 102/103. Keep the two local bands disjoint.
    bands=dict(cfg['patch']['colors'],blue=[[100,124]],skyblue=[[91,99]])
    local = dict(cfg, patch=dict(cfg['patch'],colors=bands),line=dict(cfg['line'], v_split=.42),
                 follow=dict(cfg['follow'], kd=.02, max_cmd=.4))
    return nav, local


def _blue_read(cam, previous, last):
    frame = cam.read()
    now = time.monotonic()
    require(0 < now-last < .15 and isinstance(frame, np.ndarray)
            and frame.shape == (240, 320, 3) and frame.dtype == np.uint8
            and (previous is None or not np.array_equal(previous, frame)),
            'invalid, repeated or delayed N02 frame')
    return frame.copy(), now


def _blue_view(frame, cfg):
    a = analyze(frame, cfg)
    require(all(v < .06 for k, v in a.patch_fracs.items() if k != 'blue'),
            'unexpected colour before N02')
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    pc = cfg['patch']
    blue = np.zeros(h.shape, dtype=bool)
    for lo, hi in pc['colors']['blue']:
        blue |= (lo <= h) & (h <= hi)
    blue &= (s >= pc['s_min']) & (v >= pc['v_min'])
    # The left shelf bar can obscure part of the patch. Its upper edge must
    # still appear on both sides of the central line until the last few rows.
    left = blue[:, 50:150].sum(axis=1) >= 10
    right = blue[:, 170:270].sum(axis=1) >= 10
    rows = np.flatnonzero((left | right) & (np.arange(240) >= 60))
    top = bottom = None
    if len(rows):
        top, bottom = int(rows[0]), int(rows[-1])
        require(top >= 85 and (top >= 226 or
                (left[top:top+10].any() and right[top:top+10].any())),
                'unbalanced blue patch')

    # Only the black component connecting the near floor to the *right*
    # horizontal stripe counts. The D02 shelf extends to the left.
    ink = ((v < 86) & ~blue).astype(np.uint8)
    ink[:57] = 0
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    ids, counts = np.unique(labels[229:239, 125:310], return_counts=True)
    candidates = [int(k) for k, n in zip(ids, counts) if k and n >= 70]
    require(len(candidates) == 1, 'N02 near stripe lost or ambiguous')
    key = candidates[0]
    require(600 <= stats[key, 4] <= 12000, 'N02 floor obstructed')
    region = labels == key
    arc = region[:, 232:281:2]
    depth = arc.sum(axis=0)
    valid = (depth >= 2) & (depth <= 62)
    require(valid.sum() >= 13, 'right bend no longer visible')
    ys = arc.argmax(axis=0)[valid]
    bend = float(np.median(ys))
    require(60 <= bend <= 228 and np.ptp(ys) <= 45
            and np.median(ys[:5]) >= np.median(ys[-5:])-6, 'unclear right bend')
    near = np.flatnonzero(region[229:239].sum(axis=0) >= 4)
    require(len(near) >= 9 and near[-1] >= 145, 'missing N02 ground stripe')
    return a, top, bottom, bend, int(near[-1])


def _blue_start(view, follow):
    a, top, bottom, bend, near = view
    if 'N02_RESUME' in globals() and N02_RESUME:
        require(top is not None and 114<=top<=142 and bottom>=219 and 82<=bend<=108
                and .28<=a.patch_fracs['blue']<=.60 and bend+12<=top and 150<=near<=190,
                'not the confirmed E10 view')
    else:
        require(top is not None and 89 <= top <= 121 and 168 <= bottom <= 204
                and .13 <= a.patch_fracs['blue'] <= .32 and 60 <= bend <= 98
                and bend+12 <= top and 153 <= near <= 188, 'not the confirmed N03 view')
    x = follow.target(a, None, lw=22.)
    require(x is not None and abs(x-156.5) < 12, 'N03 stripe misaligned')
    return float(x)


def check_blue(cam, cfg):
    _, local = _blue_profile(cfg)
    follow = Follower(local)
    follow.reacquire()
    sample = []
    previous, last = None, time.monotonic()
    for _ in range(8):
        previous, last = _blue_read(cam, previous, last)
        view = _blue_view(previous, local)
        x = _blue_start(view, follow)
        sample.append((x, view[1], view[2], view[3]))
    require(np.max(np.ptp(sample, axis=0)) < 6, 'unstable blue reference')
    return round(float(np.mean(sample, axis=0)[0]), 1)


def _blue_depth(y):
    # Approximate ground projection for display only. No speed integration.
    return 244. + 3006.*(239.-y)/(239.-y + y*4900./220.)


def run_blue(cam, cfg, motors, frames, details):
    motors.stop()
    nav, local = _blue_profile(cfg)
    follow = Follower(local)
    follow.reacquire()
    tracker = PatchTracker(local)
    stall = StallGuard(STALL_DEFAULT)
    cmd = (0., 0.)
    prev = origin = peak = arc0 = arc_peak = exit_arc = None
    absent = 0
    seen = False
    straight = True
    travel = 0.
    trace = []
    limit = Limit(motors, 8.5)
    progress = last = limit.start
    try:
        while True:
            prev, now = _blue_read(cam, prev, last)
            dt, last = now-last, now
            require(limit.valid(), 'N02 time limit')
            frames.append((now-limit.start, prev))
            view = _blue_view(prev, local)
            a, top, bottom, bend, near = view
            first = origin is None
            if first:
                x = _blue_start(view, follow)
                origin = peak = top
                arc0 = arc_peak = bend
                # Keep the original N03 frame as display origin on a continuation.
                reference = 109 if globals().get('N02_RESUME') else origin
            stall.update(prev, cmd)
            require(not stall.stalled, 'N02 stall')
            require(arc_peak-4 <= bend <= arc_peak+18, 'N02 bend jumped')
            old_arc = arc_peak
            arc_peak = max(arc_peak, bend)
            found = tracker.update(a)
            if found:
                require(found == 'blue' and not seen, 'unexpected N02 visit')
                nav.on_patch(found, travel)
                req = nav.pop_stop() or {}
                require(req.get('reason') == 'nav_hold' and req.get('node') == 'N02'
                        and nav.where()['edge'] == 'E11' and nav.where()['dir'] == 'fwd'
                        and not nav.relocalized and not nav.spur, 'wrong N02 observation')
                seen = True
            if top is not None:
                require(not absent and peak-5 <= top <= peak+20, 'blue reference jumped')
                require(bottom >= 165 and (top < 170 or bottom >= 231),
                        'blue edge obscured')
                if top >= peak+2:
                    peak, progress = top, now
                travel = round(_blue_depth(reference)-_blue_depth(peak), 1)
                require(peak < 165 or seen, 'N02 not recognised')
            else:
                require(seen and peak >= 220 and arc_peak >= arc0+19
                        and a.patch_fracs['blue'] < .02, 'premature blue loss')
                if not absent:
                    exit_arc, progress = bend, now
                absent += 1
                if bend > old_arc:
                    progress = now
                # A fixed image column intersects different points of the bend.
                # This is only an approximate visual displacement for display.
                travel = round(_blue_depth(reference)-_blue_depth(peak)
                               + _blue_depth(exit_arc)-_blue_depth(arc_peak), 1)
            require(now-progress < .85, 'N02 floor stopped progressing')
            require(0 <= travel <= 350., 'N02 visual distance out of range')
            if not trace or bend >= trace[-1][2]+3:
                trace.append((round(now-limit.start, 3), top, bend))
            if bend >= 207 or near >= 304:
                require(absent >= 4 and bend >= 185 and bend-exit_arc >= 30,
                        'bend reached without blue exit')
                limit.send(0., 0.)
                if 'trial_frame' in globals():
                    trial_frame(travel)
                return 'N02_curve_limit', travel

            # Only steer on the straight stem. Once the curve reaches the
            # control row its visible arc is a progress reference, never a target.
            if straight and (peak >= 140 or absent):
                straight = False
                follow.reacquire()
            if straight:
                require(152 <= near <= 192, 'lost E10 alignment')
                if not first:
                    x = follow.target(a, None, lw=22.)
                require(x is not None and abs(x-160) <= 16, 'unsafe E10 target')
            else:
                x = 160.
            cmd = follow.command(x, a.w, dt)
            require(all(.16 <= v <= .4 for v in cmd) and abs(cmd[0]-cmd[1]) < .13,
                    'unsafe E10 command')
            require(limit.valid(), 'N02 camera processing timeout')
            if peak >= origin+4 and arc_peak > arc0 and 'trial_frame' in globals():
                trial_frame(travel)
            limit.send(*cmd)
    finally:
        limit.close()
        dual_motion=bool(seen and len(trace)>=4 and peak is not None and peak-origin>=15
                         and arc_peak-arc0>=10)
        details.update(blue_exit=absent >= 4, blue_motion=dual_motion, blue_trace=trace,
                       blue_top=peak, curve_y=arc_peak, blue_seen=seen,
                       elapsed_s=round(time.monotonic()-limit.start, 3),
                       route=['N03', 'N02'], visual_mm=travel)
        try:
            detected, evidence = floor_motion(frames[:60])
            details.update(blue_motion=bool(detected or dual_motion), blue_floor=evidence)
        except Exception as exc:
            details['blue_floor_error'] = str(exc)[:100]
