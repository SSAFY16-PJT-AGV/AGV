"""Jetson 02 single supervised N06 approach with the original team navigator.

No camera angle, arm, turn, reverse, line search, restart, or delivery operation.
The default run is a stationary preview. Python 3.6.
"""
import math
import json
import signal
import sys
import threading
import time

from agv import arm, robotcfg
from agv.linecam import analyze
from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner
from agv.tools import drive_02

if 'PatchExit' not in globals():
    from agv.patch_exit import PatchExit, offset_analysis


class TrialLog(object):
    def __init__(self):
        self.events = []
        self.clock = time.monotonic

    def log(self, kind, odo=None, **fields):
        ev = dict(fields, type=kind, seq=len(self.events), odo=odo)
        self.events.append(ev)
        return ev


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


class ShortN06Runner(ExploreRunner):
    """Disambiguate only the mapped left shelf tee while approaching a stop."""
    def _decide_split(self, onset):
        a = self.last_an
        req = self._stop_req or {}
        loc = self.ex.where() or {}
        if (self.state != 'follow' or self.patch.active != 'yellow'
                or a.patch_fracs['yellow'] < self.cfg['patch']['on_frac']
                or self.choice or self.v_plan or self.ex.spur or self.crossing
                or self.pending or self.search_side or self.lost_s
                or req.get('node') != 'N06' or req.get('reason') != 'nav_arrived'
                or loc.get('last_node') != 'N06' or loc.get('next_node') != 'J06'
                or loc.get('dir') != 'fwd' or loc.get('candidates') != 1):
            raise RuntimeError('unconfirmed split')
        # The straight stripe must be continuous across seven scan rows.
        # The other band must slope in from the left and be wider at the tee.
        x = through_line(a)
        i = a.ctrl_idx
        row = a.rows[i][1]
        upper = [pts for _,pts in a.rows[i-3:i] if len(pts)==2]
        require(len(row)==2 and row[0] < 130 and x-row[0] > 45 and upper
                and row[0]-upper[0][0] > 12 and a.widths[i][0] > 1.3*a.widths[i][1]
                and self.follow.last_x is not None and abs(x-self.follow.last_x) < 12,
                'unknown branch geometry')
        self.split_as_tee = 'left'
        self.log.log('note',self.odo,msg='N06 left shelf tee, through line confirmed')


def approach(cfg, retry=False):
    # This process stops the motor before confirming the exit. Avoid double detection.
    cfg = dict(cfg, patch=dict(cfg['patch'], stop_on_exit=False))
    graph = NavMap.load(drive_02.MAP)
    require(graph.by_color['yellow'] == 'N06' and graph.spur_parent('D06') == 'N06'
            and graph.spur_side_at('N06', 'f') == 'left', 'map mismatch')
    nav = Navigator(graph, start='N06', start_dir='f', stop_offset_mm=cfg['patch']['length_mm']/2.)
    nav.set_goal('N06')
    cls = ShortN06Runner if retry else ExploreRunner
    runner = cls(cfg, TrialLog(), mode='drive', explorer=nav, robot_id='physical-2',
                           speed_mm_s=cfg['robot']['speed_mm_s'])
    runner.follow.reacquire()
    return runner


def guard(r, image, dt):
    require(image is not None and image.shape[:2] == (240, 320) and 0 < dt < .15,
            'camera gap')
    pair = r.step(image, dt)
    require(r.odo <= 350, 'distance limit')
    if r.finished:
        return (0., 0.)
    require(r.state == 'follow', 'unexpected state ' + str(r.state))
    require(not r.stall.stalled, 'stall detected')
    require(r.lost_s == 0 and not r.search_side, 'lost line')
    require(not r.choice and not r.v_plan and not r.ex.spur, 'branch or pivot requested')
    require(r.last_an.rows[r.last_an.ctrl_idx][1] or
            (r.follow.missed == 0 and r.odo > 0 and any(r.last_an.rows[j][1]
             for j in range(r.last_an.ctrl_idx + 1, len(r.last_an.rows)))),
            'near line absent')
    require(all(math.isfinite(v) and 0 < v <= .45 for v in pair), 'outside forward range')
    if r.odo >= 24:
        stop = r._stop_req or {}
        require(stop.get('node') == 'N06' and stop.get('reason') == 'nav_arrived'
                and 0 < stop.get('pos', 0) <= 340, 'no yellow stop plan')
    if r.patch.active not in (None, 'yellow'):
        raise RuntimeError('unexpected color')
    return pair


def through_line(a):
    """The D06 spur splits off left. Follow the continuous trunk, never that spur."""
    trunk = []
    for i in range(a.ctrl_idx - 6, a.ctrl_idx + 1):
        row = a.rows[i][1]
        require(len(row) in (1, 2), 'no continuous main line')
        if len(row) == 2:
            require(row[0] < a.w/2. and row[1]-row[0] > 30, 'unexpected spur')
        trunk.append(row[-1])
    require(all(abs(x-a.w/2.) < 60 for x in trunk) and
            all(abs(x-y) < 12 for x,y in zip(trunk,trunk[1:])), 'main line not aligned')
    return trunk[-1]


def clear_mainline(a):
    """Post-exit check: only a continuous straight stripe at and around the steering row."""
    points = []
    for _, row in a.rows[a.ctrl_idx-3:a.ctrl_idx+2]:
        require(len(row) == 1 and abs(row[0]-a.w/2.) < 44, 'unclear mainline after patch')
        points.append(row[0])
    require(len(points) == 5 and max(points)-min(points) < 16, 'line bending after patch')
    require(max(a.patch_fracs.values()) < .04, 'colour returned after patch')
    return points[3]


def stationary_edge(cam, cfg):
    import numpy as np
    last, prev, xs = time.monotonic(), None, []
    for i in range(8):
        frame = cam.read()
        now = time.monotonic()
        require(frame is not None and frame.shape == (240,320,3) and 0 < now-last < .15,
                'camera not ready at edge')
        require(prev is None or not np.array_equal(prev,frame), 'repeated image')
        xs.append(clear_mainline(offset_analysis(frame,analyze(frame,cfg),cfg)))
        prev, last = frame.copy(), now
    require(max(xs)-min(xs) < 6 and abs(sum(xs)/len(xs)-185.5) < 16,
            'image no longer matches the N06 edge')
    return round(sum(xs)/len(xs),1)


def stationary(cam, cfg, retry=False):
    import numpy as np
    test = approach(cfg, retry)
    last = time.monotonic()
    positions = []
    previous = None
    for i in range(8):
        frame = cam.read()
        now = time.monotonic()
        require(frame is not None and 0 < now-last < .15, 'camera not ready')
        require(previous is None or not np.array_equal(frame, previous), 'repeated image')
        previous = frame.copy()
        a = analyze(frame, cfg)
        row = a.rows[a.ctrl_idx][1]
        if retry:
            positions.append(through_line(a))
        else:
            require(len(row) == 1 and abs(row[0]-a.w/2.) < a.w*.25, 'no single forward line')
            positions.append(row[0])
        require(.20 <= a.patch_fracs['yellow'] <= (.50 if retry else .32), 'not the confirmed N06 entry')
        require([k for k,v in a.patch_fracs.items() if v >= cfg['patch']['on_frac']] == ['yellow'],
                'ambiguous color')
        guard(test, frame, now-last)
        if retry:
            require(abs(test.follow.last_x-positions[-1]) <= 12, 'wrong branch')
        last = now
    require(max(positions)-min(positions) < 6 and test.patch.active == 'yellow' and
            (test._stop_req or {}).get('node') == 'N06' and not test.finished, 'unstable line or patch')
    return round(sum(positions)/len(positions),1)


class Limit(object):
    """A local timeout can stop the motor adapter even while the camera read blocks."""
    def __init__(self, motors, seconds=2.45):
        self.motors = motors
        self.seconds = seconds
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.start = self.last = time.monotonic()
        self.watch = threading.Thread(target=self.observe, daemon=True)
        self.watch.start()

    def valid(self):
        now = time.monotonic()
        return now-self.last < .15 and now-self.start < self.seconds

    def observe(self):
        while not self.done.wait(.01):
            with self.lock:
                if not self.valid():
                    self.done.set()
                    self.motors.stop()
                    return

    def send(self, left, right):
        with self.lock:
            require(not self.done.is_set() and self.valid(), 'local timeout')
            self.motors.set(left, right)
            self.last = time.monotonic()

    def close(self):
        self.done.set()
        with self.lock:
            self.motors.stop()
        self.watch.join(.3)


def advance_from_edge(cam, cfg, motors, frames, result, reference=185.5, center=False):
    """One straight segment only, with an independently timed motor stop."""
    import numpy as np
    from agv.linecam import Follower
    from agv.runner import StallGuard, STALL_DEFAULT
    follower = Follower(cfg)
    follower.reacquire()
    stall = StallGuard(STALL_DEFAULT)
    # Two separately supervised starts. The second is only for the operator-
    # confirmed position with the leading edge near the middle of the patch.
    budget, deadline = (110., .90) if center else (75., .60)
    motors.stop()
    limit = Limit(motors, deadline)
    last, prev, previous_cmd, distance = limit.start, None, (0.,0.), 0.
    try:
        while True:
            f = cam.read()
            now = time.monotonic()
            dt = now - last
            require(f is not None and f.shape == (240,320,3) and 0 < dt < .15, 'camera gap')
            require(prev is None or not np.array_equal(prev,f), 'repeated image')
            prev = f.copy()
            frames.append((now-limit.start,prev))
            distance += sum(previous_cmd)*.5/cfg['follow']['base_speed']*cfg['robot']['speed_mm_s']*dt
            if distance >= budget - 1. or now-limit.start >= deadline-.01:
                break
            require(not limit.done.is_set() and limit.valid(), 'local timeout')
            a = offset_analysis(f,analyze(f,cfg),cfg)
            trunk = clear_mainline(a)
            if len(frames) == 1:
                require(abs(trunk-reference) < 6, 'line changed before motion')
            x = follower.target(a, None)
            require(x is not None and abs(x-trunk)<8, 'lost mainline')
            stall.update(f,previous_cmd)
            require(not stall.stalled,'stall detected')
            cmd = follower.command(x,a.w,dt)
            require(all(.10 <= v <= .40 for v in cmd) and abs(cmd[0]-cmd[1]) < .20,
                    'unsafe steering after exit')
            speed = sum(cmd)*.5/cfg['follow']['base_speed']*cfg['robot']['speed_mm_s']
            with limit.lock:
                if limit.done.is_set() or not limit.valid():
                    break
                limit.seconds = min(deadline, now-limit.start+(budget-distance)/speed)
                if not limit.valid():
                    break
                motors.set(*cmd)
                limit.last = time.monotonic()
            previous_cmd, last = cmd, now
    finally:
        limit.close()
        result.update(offset_goal_mm=budget, offset_elapsed=round(time.monotonic()-limit.start,3))
    return ('offset_limit' if distance >= budget-1. else 'offset_timeout',
            round(min(distance,budget),1))


def run_once(cam, cfg, motors, frames=None, retry=False, details=None, visual=False):
    import numpy as np
    runner = approach(cfg, retry)
    motors.stop()
    require(not visual or retry, 'visual mode requires mainline check')
    detector = (PatchExit.for_node(cfg, runner.ex.m, 'N06') if visual
                else PatchExit(cfg) if retry else None)
    limit = Limit(motors, 1.2 if retry else 2.45)
    extended = False
    best_fraction, progressed = 1., limit.start
    try:
        last = time.monotonic()
        prev = None
        while not runner.finished:
            image = cam.read()
            now = time.monotonic()
            require(image is not None and (prev is None or not np.array_equal(image, prev)), 'repeated image')
            prev = image.copy()
            if frames is not None:
                frames.append((now-limit.start, prev))
            if retry:
                require(0 < now-last < .15 and limit.valid(), 'short run timeout')
                state = detector.update(image)
                if state in ('hold', 'arrived', 'blocked'):
                    limit.close()
                    require(state != 'blocked', detector.reason)
                    while state == 'hold':
                        last = now
                        image = cam.read()
                        now = time.monotonic()
                        require(0 < now-last < .15, 'camera gap after stop')
                        state = detector.update(image)
                    require(state == 'arrived', detector.reason)
                    return 'yellow_exit', round(runner.odo,1)
                if state == 'observe':
                    limit.send(0., 0.)
                    last = now
                    continue
                if visual and detector.fraction <= best_fraction - .006:
                    best_fraction, progressed = detector.fraction, now
                if visual and now-limit.start >= .95:
                    require(now-progressed < .45, 'target stopped shrinking')
                if (visual and not extended and now-limit.start >= .8
                        and detector.movement_detected and detector.shrinking and now-progressed < .3):
                    # Extend the original limit only while the approach is progressing.
                    with limit.lock:
                        require(not limit.done.is_set() and limit.valid(), 'short run timeout')
                        limit.seconds = 2.45
                        extended = True
            pair = guard(runner, image, max(now-last, .01))
            last = now
            if runner.finished:
                break
            if retry:
                require(runner.odo < (320 if extended else 160), 'approach limit' if extended else 'short approach limit')
                require(abs(runner.follow.last_x-through_line(runner.last_an)) <= 12,
                        'not following main line')
            limit.send(*pair)
    finally:
        limit.close()
        if retry and details is not None:
            details.update(exit_state=detector.state, exit_reason=detector.reason,
                           extended=extended, stop_threshold=detector.exit_fraction,
                           yellow_fraction=round(float(detector.fraction),4),
                           yellow_motion=bool(detector.movement_detected),
                           nominal_mm=round(float(runner.odo),1), state=runner.state,
                           lost=bool(runner.lost_s), stall=bool(runner.stall.stalled),
                           branch=bool(runner.choice or runner.v_plan or runner.ex.spur))
    return runner.finish_reason, round(runner.odo,1)


def movement(frames):
    """Look for consistent downward displacement of the near yellow floor boundary."""
    import cv2
    import numpy as np
    rows = []
    for t, frame in frames:
        hsv = cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv,(19,90,50),(38,255,255))
        ys,xs = np.where(mask[105:,30:290]>0)
        if len(xs)<900:
            continue
        rows.append((round(t,3),int(np.percentile(ys,95))+105))
    if len(rows)<5:
        return False, rows[:1]+rows[-1:]
    baseline = max(x[1] for x in rows[:2])
    hits = [r for r in rows if r[0]>.06 and r[1]-baseline>=6]
    return len(hits)>=3, rows[:1]+hits[:3]+rows[-1:]


def main():
    import cv2
    return_n06 = sys.argv[1:] == ['--enable-motors', '--return-n06']
    if '--return-n06' in sys.argv[1:]:
        require(return_n06 and 'EastPlan' in globals() and 'check_return' in globals()
                and 'run_return' in globals() and 'trial_frame' in globals(),
                'single supervised N06 return required')
    pivot = sys.argv[1:] == ['--enable-motors','--turn-e10']
    if '--turn-e10' in sys.argv[1:]:
        require(pivot and 'check_turn' in globals() and 'run_turn' in globals(),
                'single supervised E10 turn required')
    blue02 = sys.argv[1:] == ['--enable-motors', '--blue-n02']
    if '--blue-n02' in sys.argv[1:]:
        require(blue02 and 'check_blue' in globals() and 'run_blue' in globals(),
                'single supervised N02 command required')
    cv2.setNumThreads(1)
    from agv.hw import make_motors, open_camera
    from agv.tools.drive_02 import camera_pose, check_identity, read_profile, measurements
    check_identity(True)
    pose, missing = measurements(read_profile())
    require(not missing, 'incomplete profile')
    def settings():
        check_identity(True)
        c = robotcfg.resolve(robot='physical-2').cfg
        require(c['robot']['id']=='physical-2' and c['robot']['speed_mm_s']==150
                and c['geom']['patch_ahead_mm']==260 and c['geom']['ctrl_ahead_mm']==278
                and c['patch']['length_mm']==150 and c['follow']['base_speed']==.3
                and c['robot']['trim']==0 and c['robot']['invert_left'] is False
                and c['robot']['invert_right'] is False and c['arm']['servo_angles'] is None
                and c['link']['resume_after_reconnect'] is False, 'profile changed')
        measured=camera_pose()
        print('Camera pose, degrees 1=%s 5=%s' % (measured['1'],measured['5']),flush=True)
        require(arm.pose_diff(measured,pose) <= arm.POSE_TOL_DEG, 'camera angle changed')
        return c
    cfg = settings()
    cam = open_camera('gst', cfg['camera'])
    try:
        resume03 = sys.argv[1:] == ['--enable-motors', '--continue-n03']
        align03 = sys.argv[1:] == ['--enable-motors', '--align-n03']
        route03 = resume03 or align03 or sys.argv[1:] == ['--enable-motors', '--route-n03']
        center = sys.argv[1:] == ['--enable-motors', '--n06-center']
        edge = center or sys.argv[1:] == ['--enable-motors', '--n06-edge']
        visual = sys.argv[1:] == ['--enable-motors', '--n06-visual']
        retry = visual or sys.argv[1:] == ['--enable-motors', '--n06-short']
        check = stationary_edge if (edge or route03) else lambda camera,config: stationary(camera,config,retry)
        if resume03:
            check = check_03
        if align03:
            check = check_centre
        if blue02:
            check = check_blue
        if pivot:
            check = check_turn
        if return_n06:
            check = check_return
        def check_stationary():
            try:
                return check(cam, cfg)
            except RuntimeError:
                if (route03 or blue02 or pivot or return_n06) and 'after_stop_photo' in globals():
                    f = cam.read()
                    if f is not None:
                        after_stop_photo([(0., f)])
                raise
        x = check_stationary()
        token = 'TURN' if pivot else 'N02' if blue02 else 'N03' if route03 else 'N06'
        print('%s pass, camera line x=%s. Vehicle stationary.'%(token,x),flush=True)
        if not return_n06 and not pivot and not blue02 and not route03 and not edge and not retry and sys.argv[1:] != ['--enable-motors']:
            return
        require(sys.stdin.isatty() and sys.stdout.isatty(), 'local operator required')
        if sys.platform.startswith('linux'):
            import termios
            termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
        if pivot:
            print('ONE pivot only here. Check full swept area, empty vehicle and cutoff. No forward travel or arm.',flush=True)
        elif return_n06:
            seconds = 5.4 if globals().get('YELLOW_OFFSET') else 12 if globals().get('CENTER_RETURN') else 25
            print('ONE approach to N06, %s seconds maximum. Empty vehicle, no arm, no restart. Keep power cutoff ready.'%
                  seconds,flush=True)
        else:
            print('ONE approach only. No shelf turn, no arm. Keep physical power cutoff ready.',flush=True)
        print('Clear the route. Enter %s only when ready. Other input cancels.'%token,flush=True)
        check_time = time.monotonic()
        answer = input().strip()
        require(time.monotonic()-check_time < 60, 'confirmation expired')
        require(answer in (token,token.lower()),
                'confirmation missing' if not answer else 'confirmation mismatch')
        require(settings()==cfg, 'settings changed')
        cam.read()
        recheck = check_stationary()
        require(abs(recheck-x)<6.,'vehicle moved since check')
        frames = []
        result = dict(reason='interrupted',stop_commanded=False,estimated_mm=None)
        motors = make_motors(cfg)
        try:
            if return_n06:
                result['reason'],result['estimated_mm'] = run_return(cam,cfg,motors,frames,result)
            elif pivot:
                result['reason'] = run_turn(cam,cfg,motors,frames,result)
            elif blue02:
                result['reason'],result['estimated_mm'] = run_blue(cam,cfg,motors,frames,result)
            elif align03:
                result['reason'],result['estimated_mm'] = align_03(cam,cfg,motors,frames,result)
            elif resume03:
                result['reason'],result['estimated_mm'] = continue_03(cam,cfg,motors,frames,result)
            elif route03:
                result['reason'],result['estimated_mm'] = run_route(cam,cfg,motors,frames,result)
            elif edge:
                result['reason'],result['estimated_mm'] = advance_from_edge(cam,cfg,motors,frames,result,recheck,center)
            else:
                result['reason'],result['estimated_mm'] = run_once(cam,cfg,motors,frames,retry,result,visual)
        except (KeyboardInterrupt,Exception) as exc:
            result['reason'] = str(exc)[:120] or type(exc).__name__
        finally:
            motors.stop()
            result['stop_commanded']=True
        print('STOP issued. reason=%s, estimated mm=%s'%(result['reason'],result['estimated_mm']),flush=True)
        result['frames']=len(frames)
        if return_n06:
            result['motion_detected'] = result.get('return_motion') is True
        else:
            result['motion_detected'],result['yellow_y']=movement(frames)
            result['motion_detected'] |= result.get('yellow_motion', False)
        if pivot:
            result['motion_detected'] = result.get('turn_motion',False)
        if edge or route03 or blue02:
            result['motion_detected'] = False
            try:
                result['motion_detected'],result['floor_motion'] = floor_motion(frames[:60])
            except Exception as exc:
                result['motion_error'] = str(exc)[:100]
            if route03:
                result['motion_detected'] |= result.get('red_motion',False)
            if blue02:
                result['motion_detected'] |= result.get('blue_motion',False)
        print('AGV_TRIAL '+json.dumps(result),flush=True)
        if (pivot or return_n06) and 'after_stop_photo' in globals():
            time.sleep(.3)
            cam.read()
            after_stop_photo([(0.,cam.read())])
        if (retry or edge or route03 or blue02) and 'after_stop_photo' in globals():
            after_stop_photo(frames)
    finally:
        cam.close()


def interrupt(*args):
    raise KeyboardInterrupt()


if __name__ == '__main__':
    for sig in (signal.SIGHUP,signal.SIGTERM):
        signal.signal(sig,interrupt)
    main()
