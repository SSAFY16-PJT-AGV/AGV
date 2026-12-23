"""One attended in-place pivot on the observed E10 segment. No route release."""
import time
import numpy as np
from agv.linecam import analyze
from agv.runner import ExploreRunner, StallGuard, STALL_DEFAULT
from agv.nav import NavMap
from agv.tools import drive_02
if __name__ != '__main__':
    from field02.approach import Limit, TrialLog, require


def turn_profile(cfg):
    graph=NavMap.load(drive_02.MAP)
    require(cfg['robot']['id']=='physical-2' and cfg['geom']['ctrl_ahead_mm']==278
            and cfg['patch']['length_mm']==150 and graph.by_color['blue']=='N02'
            and graph.edges['E10']['from']=='N03' and graph.edges['E10']['to']=='N02'
            and graph.branches_seen('J07','r').get('right')=='E8~r','E10 profile changed')
    bands=dict(cfg['patch']['colors'],blue=[[100,124]],skyblue=[[91,99]])
    line=dict(cfg['line'],v_split=.42)
    if globals().get('TURN_REMAINDER') and not globals().get('TURN_TRIM'):
        # At the confirmed right angle the upper rows look off the mat.
        line.update(roi_top=.56,rows=9)
    if globals().get('TURN_FINAL'):
        line.update(v_auto=False,v_max=102)
    return dict(cfg,patch=dict(cfg['patch'],colors=bands),line=line)


def turn_frame(cam,prev,last):
    image=cam.read()
    now=time.monotonic()
    require(0<now-last<.15 and isinstance(image,np.ndarray) and image.shape==(240,320,3)
            and image.dtype==np.uint8 and not np.array_equal(image,prev),'turn camera gap or freeze')
    return image.copy(),now


def turn_origin(an):
    if globals().get('TURN_TRIM'):
        x=red_axis(an)
        require(205<=x<=278,'not the stopped red view')
        return x
    if globals().get('TURN_FINAL'):
        stripe=an.rows[an.ctrl_idx][1]
        require(len(stripe)==1 and 2<stripe[0]<36 and max(an.patch_fracs.values())<.035
                and not any(55<x<270 for _,row in an.rows for x in row),
                'not the stationary oblique view')
        return float(stripe[0])
    if globals().get('TURN_REMAINDER'):
        require(not any(an.raw) and max(an.patch_fracs.values())<.028
                and 105<an.mat_v<245,'not the confirmed clear side view')
        return 0.
    near=an.rows[-1][1]
    mid=an.rows[an.ctrl_idx][1]
    upper=an.rows[an.ctrl_idx-3][1]
    # The stationary image after braking has only the last ~10 rows of
    # blue left (0.043 ROI fraction). Check the right arc as well.
    require(.024<an.patch_fracs['blue']<.19 and len(near)==len(mid)==len(upper)==1
            and 147<=near[0]<=184 and 160<=mid[0]<=203 and 10<upper[0]-mid[0]<73
            and 5<mid[0]-near[0]<38,'not the stopped E10 blue view')
    return float(near[0])


def red_axis(a):
    # Follow the right boundary of the longitudinal stripe above the D03
    # crossbar. J07 curves off to its left. Do not average across the bar.
    require(.16<a.patch_fracs['red']<.72,'lost red patch during alignment')
    xx=[]
    for j in range(3,10):
        y=a.rows[j][0]
        edges=[r for l,r in a.raw_all[j] if 7<=r-l+1<=90 and 122<r<310]
        if edges:
            xx.append(max(edges)-.06*y)
    require(len(xx)>=5 and max(xx)-min(xx)<29,'red longitudinal stripe ambiguous')
    return float(np.median(xx))


def trim_right(cam,cfg,motors,frames,details):
    prev=origin=peak=None
    cmd=(0.,0.)
    trace=[]
    stall=StallGuard(STALL_DEFAULT)
    started=None
    count=0
    limit=Limit(motors,3.2)
    last=progress=limit.start
    try:
        while True:
            prev,last=turn_frame(cam,prev,last)
            frames.append((last-limit.start,prev))
            a=analyze(prev,cfg)
            x=red_axis(a)
            if origin is None:
                origin=peak=turn_origin(a)
            stall.update(prev,cmd)
            require(not stall.stalled,'alignment stalled')
            require(peak-20<x<peak+7,'unexpected red stripe shift')
            if x<peak-2:
                peak=x
                progress=last
            require(last-progress<.60,'alignment did not progress')
            trace.append((round(last-limit.start,3),round(x,1)))
            if x<=167:
                motors.stop()
                require(x>=148,'alignment overshoot')
                return 'red through stripe centered; verify heading'
            cmd=(.22,-.22)
            requested=time.monotonic()
            limit.send(*cmd)
            if started is None:
                started=requested
            count+=1
    finally:
        ended=time.monotonic()
        limit.close()
        details.update(action='trim_right',turn_side='right',turn_trace=trace,
                       command_count=count,pivot_command=[.22,-.22],angle_sensor=False,
                       remainder=True,final_alignment=True,elapsed_s=round(time.monotonic()-limit.start,3),
                       command_span_s=round(min(ended,limit.last+.15,limit.start+limit.seconds)-started,4) if count else 0.,
                       turn_motion=bool(count>=4 and origin-peak>16))


def check_turn(cam,cfg):
    cfg=turn_profile(cfg)
    sample=[]
    prev,last=None,time.monotonic()
    for _ in range(7):
        prev,last=turn_frame(cam,prev,last)
        sample.append(turn_origin(analyze(prev,cfg)))
    require(max(sample)-min(sample)<6.,'E10 image unstable')
    return round(sum(sample)/len(sample),1)


def run_turn(cam,cfg,motors,frames,details):
    motors.stop()
    cfg=turn_profile(cfg)
    if globals().get('TURN_TRIM'):
        return trim_right(cam,cfg,motors,frames,details)
    r=ExploreRunner(cfg,TrialLog(),mode='drive',robot_id='physical-2')
    require(r.rc['pivot_speed']==.22 and r.rc['pivot_timeout_s']==8.,'pivot profile changed')
    r._start_uturn('left')
    stall=StallGuard(STALL_DEFAULT)
    prev=None
    cmd=(0.,0.)
    absent=False
    empty=False
    from_left=False
    moved=False
    trace=[]
    started=None
    last_sent=None
    sends=0
    remainder=globals().get('TURN_REMAINDER',False)
    final=globals().get('TURN_FINAL',False)
    limit=Limit(motors,5.5 if final else 8.)
    last=limit.start
    try:
        while True:
            image,now=turn_frame(cam,prev,last)
            t=now-limit.start
            a=analyze(image,cfg)
            if prev is None:
                origin=turn_origin(a)
            frames.append((t,image))
            stall.update(image,cmd)
            require(not stall.stalled,'turn stalled')
            near=a.rows[-1][1]
            if not remainder and not moved and any(origin+18<x<298 for x in near) and a.patch_fracs['blue']>.02:
                moved=True
            stripe=a.rows[a.ctrl_idx][1]
            if remainder and from_left and stripe and 115<max(stripe)<186:
                moved=True
            if len(frames)%4==1:
                trace.append([round(t,2),stripe,round(a.patch_fracs['blue'],3)])
            if t>.3 and not any(pts for _,pts in a.rows[a.ctrl_idx-2:]):
                absent=True
            if absent:
                require(a.patch_fracs['blue']<.04,'blue returned during turn')
            if final:
                # After reboot the shelf tip is still visible at far left.
                # It is short and slopes steeply. Acquire only the long,
                # uninterrupted through stripe that enters from image left.
                rows=[xs for _,xs in a.rows[2:7]]
                if all(rows):
                    xx=[max(xs) for xs in rows]
                    if max(xx)-min(xx)<26 and all(abs(i-j)<10 for i,j in zip(xx,xx[1:])):
                        x=xx[3]
                        if x<118:
                            from_left=True
                        if from_left and x>120:
                            moved=True
                        if from_left and x>=155:
                            motors.stop()
                            require(x<=180,'stripe overshoot')
                            return 'E10 eastbound line; verify heading'
                if from_left and any(185<x<250 for x in stripe):
                    raise RuntimeError('stripe passed center')
                if t>.3 and not stripe:
                    empty=True
                cmd=(-r.rc['pivot_speed'],r.rc['pivot_speed'])
            else:
                cmd=r._step_pivot(a,now-last)
            empty=empty or r._piv.get('empty',False)
            if cmd==(0.,0.):
                motors.stop()
                require(r.state=='follow' and empty and not r.finished,'pivot timeout')
                return 'E10 pivot stopped at stripe; verify heading'
            require(cmd==(-.22,.22) and r.state=='pivot' and not r.finished,'unexpected pivot command')
            if not final and absent and not empty and any(abs(x-160)<24 for x in stripe):
                raise RuntimeError('stripe returned without a clear gap')
            # A left pivot brings the eastbound stripe in from image left.
            # Stop at its first center crossing, even if it is only visible
            # there for one frame. Never request a second revolution.
            if not final and empty and stripe:
                if from_left and 156<=max(stripe)<=190 and len([x for x in stripe if x>=156])==1:
                    motors.stop()
                    return 'E10 stripe at center; verify heading'
                if from_left and any(190<x<250 for x in stripe):
                    raise RuntimeError('stripe passed center')
                from_left=from_left or max(stripe)<(100 if remainder else 140)
            requested=time.monotonic()
            limit.send(*cmd)
            if started is None:
                started=requested
            last_sent=requested
            sends+=1
            prev,last=image,now
    finally:
        ended=time.monotonic()
        limit.close()
        details.update(action='turn_left',turn_trace=trace,empty_seen=empty,
                       pivot_command=[-.22,.22],turn_side='left',command_count=sends,
                       remainder=remainder,final_alignment=final,angle_sensor=False,
                       last_command_s=round(last_sent-limit.start,4) if sends else None,
                       command_span_s=round(max(0.,min(ended,limit.last+.15,limit.start+limit.seconds)-started),4) if sends else 0.,
                       turn_motion=bool(moved),elapsed_s=round(time.monotonic()-limit.start,3))
