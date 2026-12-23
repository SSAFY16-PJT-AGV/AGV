"""One locally armed order per mission. Web orders may share an attended SSH terminal."""
import json
import math
import os
from pathlib import Path
import select
import signal
import sys
import time
import cv2
import numpy as np
from agv import arm, robotcfg
from agv.link import LinkController, MqttLink
from agv.nav import Navigator, NavMap
from agv.runner import ExploreRunner
from agv.spur_start import SpurNavigator
from agv.tools import drive_02
from agv.linecam import analyze
if __name__ != '__main__':
    from .n06_stop_proof import N06Proof
    from .drive_watch import DriveWatch
    from .station_checks import assert_order
    from .west_runner import WestRunner, ConfirmedWestStart
    from .west_stop_proof import WestStopProof
    from .team_steering import TeamNavigator, TeamRunner, TeamFollower
    from .d08_exit import D08Departure


def ensure(ok, reason):
    if not ok:
        raise RuntimeError(reason)


class StationLog:
    def __init__(self):
        self.clock = time.monotonic
        self.events = []

    def log(self, kind, odo=None, **fields):
        ev = dict(fields, type=kind, seq=len(self.events), odo=odo)
        self.events.append(ev)
        return ev


class ViewMismatch(RuntimeError):
    pass


def check_drive_view(actual, measured):
    # Team JETANK_2_ctrl/Untitled.ipynb: lower5(16, 25) and abs(tilt5()-target)<2.
    # Keep the independently measured floor geometry and pan/tilt check.
    if not arm.pose_diff(actual, measured) <= arm.POSE_TOL_DEG:
        raise ViewMismatch('profile or camera pose changed')
    if not abs(actual['5']-25.)<2.:
        raise ViewMismatch('camera tilt outside team setting: %.1f / 25 deg'%actual['5'])


def station_view():
    if not globals().get('WEB_OPERATOR'):
        return drive_02.camera_pose()
    # Release the serial port between observations and consecutive missions.
    from agv.tools.teach_shelf import read_bus, read_positions
    with read_bus() as (sdk,exclusive):
        rows=read_positions(sdk,exclusive)
        ensure(all(not r['moving'] for r in rows.values()),'arm moving')
        return {str(i):arm.raw_to_deg(rows[i]['position']) for i in (1,5)}


def configuration():
    drive_02.check_identity(True)
    pose, missing = drive_02.measurements(drive_02.read_profile())
    cfg = robotcfg.resolve(robot='physical-2').cfg
    r = cfg['robot']
    ensure(not missing and r['id'] == 'physical-2' and r['trim'] == 0
           and r['invert_left'] is False and r['invert_right'] is False
           and cfg['geom']['patch_ahead_mm'] == 260 and cfg['geom']['ctrl_ahead_mm'] == 278
           and cfg['patch']['length_mm'] == 150 and cfg['follow']['base_speed'] == .3
           and cfg['arm']['servo_angles'] is None and cfg['link']['resume_after_reconnect'] is False,
           'profile or camera pose changed')
    check_drive_view(station_view(),pose)
    return cfg


class StationController(LinkController):
    """Latch a stop that arrived before the first order could be committed."""
    def _consume_route_hold(self):
        if self.book.current is not None:
            return super()._consume_route_hold()
        poll=getattr(self.link,'poll_route_holds',None)
        session=getattr(self,'station_session',None)
        if self._route_hold or poll is None or not session:
            return
        expected=dict(robot_session=self.session,map_id=self.book.map_ref,
                      order_id=session+'-transit',seq=1)
        if expected in poll():
            self._route_hold=True
            self.error='nav_off_route'
            self._note('link_hold_before_first_order')


def make_controller(graph, cfg, link, proof, session, red=None):
    nav = Navigator.from_confirmed_start(graph, proof)
    if red is not None:
        runner = WestRunner(cfg,StationLog(),nav,red)
    else:
        runner = ExploreRunner(cfg, StationLog(), mode='drive', explorer=nav, robot_id='physical-2',
                               speed_mm_s=36.42*.3/.271)
    ensure(runner.rc['pivot_speed'] == .22 and runner.rc['pivot_timeout_s'] == 8., 'unexpected turn control')
    ctl = StationController(link, nav, graph.raw, start_node='N06', resume_after_reconnect=False)
    ctl.station_session = session
    ctl.attach(runner)
    return ctl


def wait_for_order(cam, graph, cfg, link, proof, session, until, west=None):
    ctl = None
    while time.monotonic() < until:
        frame = cam.read()
        stamp = time.monotonic()
        evidence = proof.observe(frame, stamp)
        if evidence is None:
            continue
        if west:
            evidence=ConfirmedWestStart('physical-2','N06','E6',west[0],evidence['reference_sha256'],
                                        True,True,True,evidence['observed_at'])
        if ctl is None:
            ctl = make_controller(graph, cfg, link, evidence, session, west[1] if west else None)
            ensure(not link.poll(), 'unexpected order before station ready')
        else:
            ctl.nav.refresh_confirmed_start(evidence)
        state = ctl.step(frame=frame)
        order = assert_order(ctl)
        if order is not None:
            ensure(time.monotonic() < until and time.monotonic()-stamp < .15, 'expired dispatch')
            return ctl, frame.copy(), stamp
        if not getattr(ctl, '_announced', False):
            ensure(state['status'] == 'IDLE' and state['last_node'] == 'N06'
                   and state['hold_ready'] is True and state['pose']['src'] == 'node', 'invalid N06 state')
            print('TEAM_READY N06 stationary. Waiting for a single N03 order.', flush=True)
            ctl._announced = True
    raise RuntimeError('no order within operator window')


def pivot_only(cam, ctl, motors, previous, stamp, result):
    """End at first rejoin. The shelf spur can also appear to be a through line."""
    runner = ctl.runner
    ensure(runner.state == 'pivot', 'not a pivot')
    initial = cv2.cvtColor(previous[128:, 32:288], cv2.COLOR_BGR2GRAY)
    count = hits = 0
    first = None
    watch = DriveWatch(motors, ctl.link, ctl, seconds=8.)
    try:
        while True:
            frame = cam.read()
            now = time.monotonic()
            dt = now-stamp
            ensure(0. < dt < .15 and isinstance(frame, np.ndarray) and frame.shape == (240,320,3)
                   and frame.dtype == np.uint8 and not np.array_equal(frame, previous), 'camera gap or freeze')
            stamp, previous = now, frame.copy()
            current = cv2.cvtColor(frame[128:, 32:288], cv2.COLOR_BGR2GRAY)
            difference = float(np.mean((initial < 85) != (current < 85)))
            hits = hits+1 if count and difference > .055 else 0
            if hits >= 3:
                result['motion_detected'] = True
            cmd = runner.step(frame, dt)
            if not any(cmd):
                watch.send(0., 0.)
                return runner.finish_reason if runner.finished else 'turn stopped; verify heading before forward travel'
            ensure(runner.state == 'pivot' and tuple(cmd) == (-.22,.22), 'unexpected motor command')
            ctl.step(frame=frame)
            assert_order(ctl)
            ensure(time.monotonic()-now < .15, 'expired frame')
            if first is None:
                first = time.monotonic()
            watch.send(*cmd)
            count += 1
            if count % 4 == 1:
                a = runner.last_an if hasattr(runner, 'last_an') else analyze(frame, runner.cfg)
                result['turn_trace'].append([round(now-watch.start, 3), round(difference,3),
                                             [round(float(x),1) for x in a.rows[a.ctrl_idx][1]]])
    finally:
        end = time.monotonic()
        watch.close()
        result.update(command_count=count, command_span_s=round(min(end, watch.last+.15, watch.start+8.)-first,4)
                      if count else 0., watch_reason=watch.reason)


def west_leg(cam, ctl, motors, previous, stamp, result):
    r = ctl.runner
    ensure(r.state=='follow' and r.ex.confirmed_start_edge=='E6','wrong westbound departure')
    watch=DriveWatch(motors,ctl.link,ctl,seconds=28.)
    start=cv2.cvtColor(previous[100:,30:290],cv2.COLOR_BGR2GRAY)
    count=hits=0
    try:
        while True:
            frame=cam.read()
            now=time.monotonic()
            dt,stamp=now-stamp,now
            ensure(0.<dt<.15 and not np.array_equal(previous,frame),'camera gap or freeze')
            previous=frame.copy()
            cmd=r.step(frame,dt)
            if not any(cmd):
                motors.stop()
            ensure(not r._exit_fault and not r.finished,r.west_reason or 'route interrupted')
            watch.check()
            ensure(time.monotonic()-stamp<.15 and min(cmd)>=0.,'stale frame or reverse')
            parked=r.center_verified and r.state=='hold' and r.hold_reason=='nav_hold'
            if parked:
                ensure(not any(cmd),'nonzero output at stop')
                # No further output. A delayed PUBACK must never revive the drive.
                watch.close()
            ctl.step(frame=frame)
            assert_order(ctl)
            if parked:
                ensure(ctl.book.finished,'stop not accepted')
            else:
                ensure(time.monotonic()-stamp<.15,'stale frame or reverse')
                watch.send(*cmd)
            count+=int(any(cmd))
            diff=float(np.mean((cv2.cvtColor(frame[100:,30:290],cv2.COLOR_BGR2GRAY)<85)!=(start<85)))
            hits=hits+1 if count>2 and diff>.04 else 0
            if hits>=3:
                result['motion_detected']=True
            trace=result['travel']
            if not trace or now-watch.start-trace[-1][0]>.2:
                trace.append([round(now-watch.start,3),round(float(r.odo),1),round(diff,3),
                              round(float(cmd[0]),3),round(float(cmd[1]),3)])
            if ctl.book.finished:
                ensure(r.center_verified and r.hold_reason=='nav_hold' and not any(cmd),'unconfirmed stop')
                result['reference_stop']=True
                return 'N03 reference stop; verify physical center'
    finally:
        watch.close()
        result.update(command_count=count,watch_reason=watch.reason,route_events=r._landmarks,
                      estimated_mm=round(float(r.odo),1),elapsed_s=round(time.monotonic()-watch.start,3),
                      blue_edge=r.blue_edge,red_exit=r.red_exit,detail=r.west_reason)


class MappedController(StationController):
    """Operator anchors a stationary patch and heading. No fabricated landmark event."""
    def state(self,now=None):
        row=super().state(now)
        if self.start_node=='D08':
            return row
        if self.book.current is None and self.here()==self.start_node:
            x,y=self.geom.nodes[self.start_node]
            row.update(pose=dict(x=x,y=y,th=round(self.geom.heading_at_end(self.entry),1),src='node'),
                       edge=None,next_node=None,progress=None,
                       dir='fwd' if self.nav.m.dir(self.entry)=='f' else 'rev')
        elif self.runner.state=='pivot' and (self.nav._uturn or {}).get('node')==self.start_node:
            # A turn in place never traverses the pre-turn edge.
            row.update(last_node=self.start_node,next_node=None,edge=None,progress=None,pose=None)
        return row


def d08_nav(graph):
    class ExitNavigator(SpurNavigator,TeamNavigator):
        pass
    nav=ExitNavigator(graph,start='D08',hold_at_end=True,stop_offset_mm=75.)
    nav.departure=D08Departure(graph,'D08')
    return nav


if __name__!='__main__' or globals().get('WEB_OPERATOR'):
    class StationCurveFollower(TeamFollower):
        """Limit differential before integration and supervision, never after dispatch."""
        def command(self,x,w,dt):
            left,right=super().command(x,w,dt)
            if (x is None or not 0<=x<w or self._scale!=1. or self.through_side
                    or not (0<left<=.45 and 0<right<=.45)):
                return left,right
            mean=(left+right)*.5
            limit=min(.139,mean-.101)
            turn=(left-right)*.5
            if limit<=0 or abs(turn)<=limit:
                return left,right
            turn=math.copysign(limit,turn)
            return mean+turn,mean-turn


def mapped_controller(graph,cfg,link,session,plan):
    from agv.nav.navigator import Hyp
    origin,entry,nodes=plan
    patches={'N%02d'%i for i in range(1,9)}
    if origin=='D08':
        ensure(entry=='E_D08' and nodes==['D08','N08','N06','J06','J07','N03'],'invalid D08 route')
        nav=d08_nav(graph)
    else:
        ensure(origin in patches and entry in graph.edges_into(origin) and type(nodes) is list
               and 2<=len(nodes)<=len(graph.nodes) and len(set(nodes))==len(nodes)
               and nodes[0]==origin and nodes[-1] in patches and nodes[-1]!=origin
               and all(n in graph.nodes and graph.kind(n)!='spur_end' for n in nodes),'invalid route')
        for a,b in zip(nodes,nodes[1:]):
            ensure(any(graph.edges[e]['from']==a for e in graph.edges_into(b)),'route discontinuity')
        outgoing,=graph.next_edges(entry)
        nav=TeamNavigator(graph,start=origin,start_dir=graph.dir(entry),hold_at_end=True,stop_offset_mm=75.)
        nav.hyps=[Hyp(outgoing,0.,0.,origin,entry)]
        nav.at_node=origin
    runner=TeamRunner(cfg,StationLog(),mode='drive',explorer=nav,robot_id='physical-2',
                         speed_mm_s=36.42*.3/.271)
    if origin=='N08' and entry=='E5' and nodes==['N08','N06']:
        runner.follow=StationCurveFollower(cfg)
    ensure(runner._visual_stops and runner._record_turns and runner.rc['pivot_speed']==.22
           and runner.rc['pivot_timeout_s']==8.,'check mapped drive profile')
    ctl=MappedController(link,nav,graph.raw,start_node=origin,resume_after_reconnect=False)
    ctl.station_session,ctl.entry=session,entry
    ctl.expected=dict(order_id=session+'-transit',seq=1,map_id='mat_ssafy_v3@v0',
                      nodes=list(nodes),released_until=nodes[-1],action_at_end={'type':'none'})
    ctl.attach(runner)
    return ctl


def check_mapped(ctl):
    r=ctl.runner
    d=getattr(ctl.nav,'departure',None)
    exiting=(ctl.start_node=='D08' and d is not None and d.phase=='pivot' and r.state=='pivot'
             and d.edge=='E6' and d.side=='left' and r._piv.get('kind')=='spur_out'
             and r._piv.get('side')=='left' and (ctl.nav.spur or {}).get('node')=='D08')
    ensure(ctl.link.connected and ctl.link.hold_ready and not ctl.link.disconnect_pending()
           and ctl.link.robot_id=='physical-2' and not ctl._strict_disconnect_latched
           and not ctl._route_hold and not ctl.error and not ctl.rejected and not ctl.resume_after_reconnect
           and ctl.tasks is None and ctl._observe_route and (not ctl.nav.spur or exiting)
           and not r.finished and not r._exit_fault,'mapped controller interrupted')
    if ctl.book.current is None:
        ensure(ctl.n_orders==0 and ctl.here()==ctl.start_node,'lost start')
        return False
    order=ctl.expected
    decision=ctl.book.check(ctl.book.current)
    ensure(ctl.n_orders==1 and order==ctl.book.current and decision.kind=='duplicate'
           and decision.digest==ctl.book.current_digest and ctl.book.at_final_release
           and ctl.nav.route==order['nodes'] and ctl.nav.target==order['released_until']
           and r.state in ('follow','pivot','hold') and r.route_observations is not None,
           'unexpected order or route')
    if r.state=='pivot' and not exiting:
        ensure(ctl.start_node!='D08','unplanned D08 turn')
        side='right' if ctl.nav.m.spur_side_at(ctl.start_node,ctl.nav.m.dir(ctl.entry))=='left' else 'left'
        ensure(r._piv.get('kind')=='uturn' and r._piv.get('side')==side
               and ctl.nav._uturn and ctl.nav._uturn.get('node')==ctl.start_node,
               'unplanned turn')
    if r.state=='hold':
        ensure(ctl.book.finished and r.hold_reason=='nav_hold' and ctl.here()==order['released_until']
               and r._sent==(0.,0.),'unconfirmed mapped stop')
    return True


def mainline_aligned(frame,gray,light,cfg):
    # A bend moves the far line first. Keep the near and actual steering
    # tolerances unchanged. Only extend the far row on one continuous track.
    for y in (212,174):
        stripe=np.flatnonzero(gray[y,80:241]<.65*light)+80
        if not 6<=len(stripe)<=56:
            return False
        offset=abs(float(np.median(stripe))-160)
        if offset<39:
            continue
        if y==212 or offset>55 or np.ptp(stripe)+1!=len(stripe):
            return False
        an=analyze(frame,cfg)
        k=an.ctrl_idx
        rows=an.raw[k-2:k+4]
        if len(rows)!=6 or any(len(r)!=1 or not 6<=r[0][1]-r[0][0]+1<=56 for r in rows):
            return False
        x=[sum(r[0])*.5 for r in rows]
        return abs(x[2]-160)<39 and max(abs(np.diff(x)))<=15 and abs(x[0]-160)<=60
    return True


def await_mapped(cam,graph,cfg,link,session,trial,plan,until):
    ctl=mapped_controller(graph,cfg,link,session,plan)
    if plan[0]=='D08' and globals().get('WEB_OPERATOR'):
        # The reference view at D08 was recorded at pan tick 509.
        pan=station_view()['1']
        ensure(abs(pan+4.4)<=arm.POSE_TOL_DEG,'profile or camera pose changed')
        ctl.nav.departure.center=159.+196.93*math.tan(math.radians(arm.raw_to_deg(509)-pan))
    prev=None
    count=0
    while time.monotonic()<until:
        frame=cam.read()
        stamp=time.monotonic()
        ensure(frame.shape==(240,320,3),'camera resolution')
        gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
        light=float(np.median(gray[90:230,50:270]))
        ensure(100<=light<=250,'floor exposure')
        if plan[0]=='D08':
            ensure(ctl.nav.departure.aligned(frame),'D08 alignment')
        else:
            ensure(mainline_aligned(frame,gray,light,cfg),'align vehicle over through line')
        if prev is not None:
            ensure(not np.array_equal(gray,prev) and cv2.absdiff(gray,prev).mean()<9,
                   'camera frozen or vehicle moved')
        prev=gray
        count+=1
        if count<5:
            continue
        if count==5:
            ensure(not link.poll(),'unexpected early order')
        row=ctl.step(frame=frame)
        if check_mapped(ctl):
            ensure(time.monotonic()<until and time.monotonic()-stamp<.15,'expired dispatch')
            return ctl,frame.copy(),stamp
        if count==5:
            ensure(row['status']=='IDLE' and row['last_node']==plan[0] and row['hold_ready'],'not ready')
            print('FIELD_READY '+trial,flush=True)
    raise RuntimeError('no order within operator window')


def mapped_failure(r):
    if r._exit_fault:
        for event in reversed(r.log.events):
            if event.get('msg')=='patch_exit_blocked':
                return 'patch_exit_blocked: '+str(event.get('reason') or 'unknown')[:120]
        return 'patch_exit_blocked'
    return str(r.finish_reason or 'route interrupted') if r.finished else 'frame processing timeout'


def mapped_leg(cam,ctl,motors,previous,stamp,result):
    r=ctl.runner
    watch=DriveWatch(motors,ctl.link,ctl,seconds=80. if ctl.start_node=='D08' else 110.)
    if r.state=='pivot' and r._piv.get('side')=='right':
        watch.PIVOT=(.22,-.22)
    baseline=cv2.cvtColor(previous,cv2.COLOR_BGR2GRAY)
    count=hits=0
    try:
        while True:
            frame=cam.read()
            now=time.monotonic()
            dt,stamp=now-stamp,now
            ensure(0.<dt<.15 and not np.array_equal(frame,previous),'camera gap or freeze')
            previous=frame.copy()
            cmd=r.step(frame,dt)
            if not any(cmd):
                motors.stop()
            watch.check()
            if not time.monotonic()-stamp<.15 or r._exit_fault or r.finished:
                raise RuntimeError(mapped_failure(r))
            parked=r.state=='hold' and r.hold_reason=='nav_hold'
            if parked:
                ensure(not any(cmd) and r.ex.at_node==ctl.expected['released_until'],'wrong stop')
                watch.close()
            ctl.step(frame=frame)
            ensure(check_mapped(ctl),'lost order')
            if parked:
                result['reference_stop']=True
                return 'target stop report; verify physical center'
            ensure(time.monotonic()-stamp<.15 and (min(cmd)>=0 or r.state=='pivot'),'stale or reverse')
            watch.send(*cmd)
            count+=int(any(cmd))
            diff=float(np.mean((cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)<85)!=(baseline<85)))
            hits=hits+1 if count>2 and diff>.04 else 0
            if hits>=3:
                result['motion_detected']=True
            trace=result['travel']
            if not trace or now-watch.start-trace[-1][0]>.2:
                trace.append([round(now-watch.start,3),round(float(r.odo),1),round(diff,3),
                              round(float(cmd[0]),3),round(float(cmd[1]),3)])
    finally:
        watch.close()
        result.update(command_count=count,watch_reason=watch.reason,estimated_mm=round(float(r.odo),1),
                      elapsed_s=round(time.monotonic()-watch.start,3))


def station_run(session, trial, archive, west=False, warm=None):
    import termios
    from agv.hw import make_motors, open_camera
    os.umask(0o077)
    ensure(Path('source.sha256').read_text() == archive and sys.stdin.isatty() and sys.stdout.isatty(),
           'station environment changed')
    web=globals().get('WEB_OPERATOR',False)
    try:
        cfg = configuration()
    except ViewMismatch:
        if not web or not west or warm is None:
            raise
        # Keep the probed control channels alive without arming, publishing a
        # position or opening motors. Only a new in-tolerance read can clear it.
        print('FIELD_VIEW_BLOCKED '+trial,flush=True)
        deadline=time.monotonic()+1800.
        while True:
            wait_station_link(warm[0],warm[1],sys.stdin,deadline,probe_only=True)
            try:
                cfg=configuration()
                break
            except ViewMismatch:
                pass
    graph = NavMap.load(drive_02.MAP)
    ref = Path('reference.jpg').read_bytes()
    plan=None
    if web:
        ensure(west and sys.stdin.isatty() and sys.stdout.isatty(),'paired west terminal required')
        termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
        print('FIELD_STEERING 2045c939 '+trial,flush=True)
        print('FIELD_STANDBY '+trial,flush=True)
        wait_station_link(warm[0],warm[1],sys.stdin,time.monotonic()+1800)
        line=input()
        token='VERIFY '+trial
        if line!=token:
            ensure(line.startswith(token+' ') and len(line)<512,'operator verification cancelled')
            plan=json.loads(line[len(token)+1:])
            ensure(type(plan) is list and len(plan)==3 and type(plan[2]) is list and plan[2]
                   and (plan[0],plan[1],plan[2][-1])!=('N06','E6','N03'),'invalid plan')
        approved=time.monotonic()
        ensure(configuration()==cfg,'configuration changed')
        activate_station_link(*warm)
    cam = open_camera('gst', cfg['camera'])
    ctl = motors = link = None
    try:
        for _ in range(10):
            cam.read()
        if not west:
            sample = N06Proof(ref, trial, True)
            for _ in range(5):
                frame = cam.read()
                evidence = sample.observe(frame, time.monotonic())
            ensure(evidence is not None, 'unverified start')
        if not web:
            termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
            print('N06 WEST to N03. ONE forward run, max 28 s. No arm, no front auto brake.'
                  if west else 'N06 view OK. ONE server-controlled LEFT pivot only, max 8 s. No forward travel or arm.',flush=True)
            print('Clear the route. Confirm N06 center, empty vehicle, full turn clearance and power cutoff.',flush=True)
            print('Enter n03 in 60 s to await ONE command. Ctrl+C cancels.',flush=True)
            ensure(select.select([sys.stdin],[],[],60)[0] and input().strip().lower()=='n03','cancelled')
            approved=time.monotonic()
        until = approved+(60. if west else 90.)
        ensure(configuration()==cfg, 'configuration changed')
        if web:
            link=warm[0]
        else:
            link = MqttLink('physical-2', '127.0.0.1', 28959, keepalive=6)
            link.enable_route_hold()
            link.start()
        ensure(link.wait_connected(8.), 'relay offline')
        deadline = time.monotonic()+6.
        while not link.hold_ready and time.monotonic() < deadline:
            time.sleep(.02)
        ensure(link.hold_ready and not link.disconnect_pending(), 'stop subscription unavailable')
        motors = make_motors(cfg)
        motors.stop()
        cam.read()
        cam.read()
        proof = WestStopProof(ref,True,approved) if west else N06Proof(ref, trial, True)
        try:
            if plan is not None:
                ctl,frame,stamp=await_mapped(cam,graph,cfg,link,session,trial,plan,until)
            else:
                ctl, frame, stamp = wait_for_order(cam, graph, cfg, link, proof, session, until,
                                                   (trial,Path('red.jpg').read_bytes()) if west else None)
        except Exception:
            motors.stop()
            after_stop_photo([(0.,cam.read())])
            raise
        result = dict(reason='interrupted', trial_id=trial, order_id=ctl.book.current['order_id'],
                      action='server_pivot', pivot_command=[-.22,.22], turn_side='left',
                      motion_detected=False, stop_commanded=False, turn_trace=[], angle_sensor=False)
        try:
            marker = 'attempted-'+session if web else globals().get('ATTEMPT_MARKER','attempted')
            with Path(marker).open('x') as out:
                out.write(trial)
            if west:
                if web:
                    print('FIELD_ACCEPTED '+trial,flush=True)
                result.update(action='server_west',travel=[],reference_stop=False)
                for key in ('pivot_command','turn_side','turn_trace'):
                    del result[key]
                if plan is not None:
                    result.update(action='server_map',nodes=plan[2],steering='2045c939')
                    result['reason']=mapped_leg(cam,ctl,motors,frame,stamp,result)
                else:
                    result['reason']=west_leg(cam,ctl,motors,frame,stamp,result)
            else:
                result['reason'] = pivot_only(cam, ctl, motors, frame, stamp, result)
        except Exception as exc:
            result['reason'] = str(exc)[:160]
        finally:
            motors.stop()
            result['stop_commanded'] = True
            if not result.get('reference_stop'):
                ctl.runner.stop('verify_forward_stop' if west else 'verify_heading')
            result['turn_events'] = [e for e in ctl.runner.log.events if e.get('msg')=='uturn_commands']
            raw = json.dumps(result, default=str, allow_nan=False)
            if web:
                with Path('forward-'+session+'.json').open('x') as out:
                    out.write(raw)
            else:
                Path('forward.json' if west else 'pivot.json').write_text(raw)
            if link.connected:
                link.publish_state(ctl.state())
            print('TEAM_RESULT '+raw, flush=True)
            time.sleep(.35)
            cam.read()
            after_stop_photo([(0.,cam.read())])
            if web and result.get('reference_stop') and link.connected:
                # Deliver the final stationary state even if the first sample was dropped.
                # Never poll or act on any further order in this mission.
                for _ in range(10):
                    if not link.connected or link.disconnect_pending():
                        break
                    link.publish_state(ctl.state())
                    time.sleep(.15)
            if web:
                ensure(link.connected and not link.disconnect_pending(),'receiver lost before stop report')
    finally:
        try:
            if motors is not None:
                motors.stop()
        finally:
            try:
                if link is not None:
                    link.stop()
            finally:
                cam.close()
    return result


def station_interrupt(*args):
    raise KeyboardInterrupt()


def inspect_arm(trial):
    """Read the five axes without homing, writing goals or enabling torque."""
    import hashlib
    drive_02.check_identity(True)
    base = Path.home()/'AGV/agv'
    files = {'tools/benchgrip.py':'4bc9ca8036263687a4db356861cb4022f1b8ff86667be7ba9e6ee37a4e9f416d',
             'perception/shelf.py':'5c74f99bee16ce56cc6466689f85a82e930625db40934a50bf5eabe06e9d600b'}
    try:
        matched = all(p.resolve()==p and p.is_file() and p.stat().st_size<500000
                      and hashlib.sha256(p.read_bytes()).hexdigest()==h
                      for p,h in ((base/n,h) for n,h in files.items()))
    except OSError:
        matched = False
    try:
        from agv.tools.teach_shelf import read_bus, capture
        with read_bus() as (sdk, exclusive):
            pose = capture(sdk,exclusive)
        ticks = [pose['ticks'][str(i)] for i in range(1,6)]
    except Exception:
        ticks = []
    print('FIELD_ARM '+trial+' '+json.dumps([matched,ticks]), flush=True)


def next_request(trial):
    import re
    import termios
    # Discard anything typed during the last order. Only a new message tied to the
    # retired trial can start a fresh standby (never a verification or a release).
    fd = sys.stdin.fileno()
    termios.tcflush(fd,termios.TCIFLUSH)
    deadline = time.monotonic()+1800.
    print('FIELD_IDLE '+trial,flush=True)
    ensure(select.select([fd],[],[],1800.)[0],'next request expired')
    line = os.read(fd,96).decode('ascii')
    match = re.fullmatch('NEXT '+trial+' ([a-f0-9]{16}) ([a-f0-9]{32})\n',line)
    ensure(match and time.monotonic()<deadline,'invalid next request or terminal closed')
    return match.groups()


def web_orders(session,trial,archive):
    used = set()
    while True:
        marker = Path('attempted-'+session)
        ensure(session not in used and trial not in used and not marker.exists()
               and not marker.is_symlink(),'reused receiver mission')
        used.update((session,trial))
        inspect_arm(trial)
        live=MqttLink('physical-2','127.0.0.1',28959,keepalive=8)
        live.enable_route_hold()
        ack=verify_mqtt_subscriptions(trial,live)
        try:
            result=station_run(session,trial,archive,True,(live,ack))
        finally:
            live.c.disconnect()
        ensure(result and result.get('stop_commanded') is True and result.get('trial_id')==trial
               and result.get('order_id')==session+'-transit','missing or mismatched stop report')
        session,trial=next_request(trial)


if __name__ == '__main__':
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, station_interrupt)
    if 'PAIRED_HASHES' in globals():
        if globals().get('WEB_OPERATOR'):
            import fcntl
            station_lock=Path('source.sha256').open('rb')
            fcntl.flock(station_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with paired_relay(PAIRED_HASHES):
            if globals().get('WEB_OPERATOR'):
                web_orders(SESSION_ID,TRIAL_ID,SOURCE_ID)
            else:
                station_run(SESSION_ID, TRIAL_ID, SOURCE_ID, True)
    else:
        station_run(SESSION_ID, TRIAL_ID, SOURCE_ID, globals().get('WEST_TRIP',False))
