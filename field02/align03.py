"""Finish the N03 stop using the N02 leading edge at the measured control row."""
import time

import cv2
import numpy as np

from agv.linecam import Follower, PatchTracker, analyze
from agv.nav import NavMap, Navigator
from agv.runner import StallGuard, STALL_DEFAULT
from agv.tools import drive_02

if __name__ != '__main__':
    from agv.patch_exit import PatchExit
    from field02.approach import Limit, require


def next_blue(frame,cfg):
    h,s,v = cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV))
    pc=cfg['patch']
    mask=np.zeros_like(h,dtype=bool)
    for lo,hi in pc['colors']['blue']:
        mask |= (lo<=h)&(h<=hi)
    mask &= (s>=pc['s_min']) & (v>=pc['v_min'])
    # Require the blue ink on both sides of the central stripe, at similar depths.
    left=mask[:,35:160]
    right=mask[:,160:285]
    bounds=[]
    for half in (left,right):
        rows=half.sum(axis=1)
        rows[:40]=0
        rows[rows<9]=0
        total=rows.sum()
        require(total>=170,'missing N02 reference')
        top,bottom=np.searchsorted(rows.cumsum(), total*np.array([.04,.98])).tolist()
        require(8<=bottom-top<=111 and bottom<225,'unreliable blue edge')
        bounds.append(bottom)
    require(abs(bounds[0]-bounds[1])<=10,'uneven N02 edge')
    return sum(bounds)*.5


def centre_profile(cfg):
    graph=NavMap.load(drive_02.MAP)
    e=graph.edges['E10']
    require((e['from'],e['to'],e['dir'])==('N03','N02','f') and not e['spur']
            and graph.by_color.get('red')=='N03' and graph.by_color.get('blue')=='N02'
            and graph.spur_side_at('N03','f')=='left'
            and abs(e['len']-cfg['patch']['length_mm']/2.-cfg['geom']['ctrl_ahead_mm'])<10
            and cfg['patch']['length_mm']==150 and cfg['geom']['ctrl_ahead_mm']==278,
            'unverified stop geometry')
    nav=Navigator(graph,start='N03',start_dir='f',stop_offset_mm=75.)
    nav.set_goal('N03')
    local=dict(cfg,line=dict(cfg['line'],v_split=.42),
               follow=dict(cfg['follow'],kd=.02,max_cmd=.4))
    return nav,local


def centre_line(a,follow):
    # Prefer the uninterrupted stripe. The N03 shelf line is on the left.
    anchors=[]
    for i in range(a.ctrl_idx-4,a.ctrl_idx+2):
        middle=[x for x,w in zip(a.rows[i][1],a.widths[i])
                if abs(x-a.w/2.)<36 and 8<=w<=37]
        require(len(middle)<=1,'ambiguous centre stripe')
        if middle:
            anchors.append(middle[0])
    require(len(anchors)>=4 and max(anchors)-min(anchors)<18,'no continuous straight stripe')
    x=follow.target(a,None,lw=22.)
    require(x is not None and abs(x-160)<32 and abs(x-np.median(anchors))<14,
            'not following straight stripe')
    return x


def check_centre(cam,cfg):
    nav,local=centre_profile(cfg)
    follow=Follower(local)
    follow.reacquire()
    track=PatchTracker(cfg)
    old,last=None,time.monotonic()
    xs,edges=[],[]
    for _ in range(8):
        frame=cam.read()
        now=time.monotonic()
        require(0<now-last<.15 and isinstance(frame,np.ndarray) and frame.dtype==np.uint8
                and frame.shape==(240,320,3) and (old is None or not np.array_equal(frame,old)),
                'stationary frame invalid')
        old,last=frame.copy(),now
        a=analyze(frame,local)
        xs.append(centre_line(a,follow))
        edges.append(next_blue(frame,cfg))
        require(.20<=a.patch_fracs['red']<=.44 and 70<=edges[-1]<=104
                and abs(xs[-1]-155.5)<14,'not at the observed N03 stopping point')
        found=track.update(a)
        if found:
            require(found=='red','unexpected colour')
            nav.on_patch(found,0.)
    stop=nav.pop_stop() or {}
    require(stop.get('reason')=='nav_arrived' and stop.get('node')=='N03'
            and nav.where()['edge']=='E10' and nav.where()['dir']=='fwd' and not nav.spur
            and track.active=='red' and max(xs)-min(xs)<6 and max(edges)-min(edges)<6,
            'unstable N03 view')
    return round(sum(xs)/len(xs),1)


def align_03(cam,cfg,motors,frames,details):
    motors.stop()
    nav,local=centre_profile(cfg)
    follow=Follower(local)
    follow.reacquire()
    detector=PatchExit.for_node(cfg,nav.m,'N03',direction='f')
    stall=StallGuard(STALL_DEFAULT)
    cmd=(0.,0.)
    prev=None
    trace=[]
    exited=None
    high=old=0
    limit=Limit(motors,5.5)
    progress=last=limit.start
    try:
        while True:
            f=cam.read()
            now=time.monotonic()
            dt=now-last
            last=now
            require(0<dt<.15 and limit.valid(),'N03 camera or time limit')
            require(isinstance(f,np.ndarray) and f.shape==(240,320,3) and f.dtype==np.uint8
                    and (prev is None or not np.array_equal(f,prev)),'bad or repeated frame')
            prev=f.copy()
            frames.append((now-limit.start,prev))
            a=analyze(f,local)
            y=next_blue(f,cfg)
            if not old:
                require(70<=y<=104 and .20<=a.patch_fracs['red']<=.44,'start changed')
            else:
                require(-5<=y-old<=14 and y>=high-6,'blue reference jumped')
            old=y
            if not high or y>=high+2.:
                high,progress=y,now
                trace.append((round(now-limit.start,3),y))
            require(now-progress<.95,'no blue edge progress')
            require(not any(v>=.06 for k,v in a.patch_fracs.items() if k not in ('blue','red')),
                    'unexpected colour')
            stall.update(f,cmd)
            require(not stall.stalled,'stall')
            if exited is None:
                state=detector.update(f,analysis=a)
                require(state!='blocked',detector.reason)
                require(y<180,'blue edge reached before red exit')
                if state in ('observe','hold','arrived'):
                    cmd=(0.,0.)
                    limit.send(*cmd)
                    if state=='arrived':
                        exited=now
                        follow.reacquire()
                    continue
            else:
                require(a.patch_fracs['red']<.04 and now-exited<3.8,'red returned or stop timeout')
                # E10 is 361.5 mm on the map and 350 mm on the drawing.
                # Its blue leading edge is 275–286.5 mm ahead at red centre.
                # The ruler placed 278 mm at row 193. Stop just before it.
                if y>=185:
                    require(len(trace)>=8 and detector.movement_detected,'insufficient edge history')
                    return 'N03_blue_reference_stop',None
            x=centre_line(a,follow)
            cmd=follow.command(x,a.w,dt)
            require(all(.10<=v<=.40 for v in cmd) and abs(cmd[0]-cmd[1])<.20,
                    'unsafe alignment steering')
            limit.send(*cmd)
    finally:
        limit.close()
        details.update(red_exit=exited is not None,red_motion=bool(detector.movement_detected),
                       exit_reason=detector.reason,blue_edge=old,blue_trace=trace,
                       elapsed_s=round(time.monotonic()-limit.start,3))
