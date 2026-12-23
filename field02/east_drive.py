"""Single, attended physical-2 mainline return. No shelf or arm commands."""
import time
import math
import numpy as np
import cv2
from agv.linecam import Follower, PatchTracker, analyze
from agv.speedcal import SpeedCal
if __name__ != '__main__':
    from field02.east_plan import EastPlan
    from field02.approach import Limit, require


def east_cfg(cfg):
    return dict(cfg,line=dict(cfg['line'],v_split=.42),
                speedcal=dict(cfg['speedcal'],row_top=.56,max_frames=440),
                follow=dict(cfg['follow'],kd=.012,max_cmd=.39))


def crossing_speed(trace):
    """Use only rows crossed by BOTH yellow edges. Times are capture times."""
    t=np.array([r[0] for r in trace if r[2] is not None],float)
    edges=np.array([r[2] for r in trace if r[2] is not None],float)
    if (len(t)<15 or not np.all(np.isfinite(t)) or not np.all(np.isfinite(edges))
            or not np.all((np.diff(t)>0)&(np.diff(t)<.32))
            or (np.diff(edges,axis=0)<-3).any() or edges[0,1]>=205 or edges[-1,0]<233):
        return None
    edges=np.maximum.accumulate(edges,axis=0)
    rows=np.arange(205,234,4)
    span=np.interp(rows,edges[:,0],t)-np.interp(rows,edges[:,1],t)
    if not np.all((span>.9)&(span<5.4)):
        return None
    speeds=150./span
    median=float(np.median(speeds))
    if np.ptp(speeds)>.08*median:
        return None
    return dict(mm_s=round(median,3),rows=rows.tolist(),
                per_row_mm_s=np.round(speeds,3).tolist(),length_mm=150)


def east_read(cam,last,previous):
    frame=cam.read()
    now=time.monotonic()
    require(0<now-last<.15 and isinstance(frame,np.ndarray) and frame.shape==(240,320,3)
            and frame.dtype==np.uint8 and not np.array_equal(frame,previous),
            'invalid or late eastbound image')
    return frame.copy(),now


def east_colors(frame,cfg,name):
    h,s,v=cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV))
    pc=cfg['patch']
    mask=np.zeros(h.shape,dtype=bool)
    for lo,hi in pc['colors'][name]:
        mask|=(lo<=h)&(h<=hi)
    mask &= (s>=pc['s_min']) & (v>=pc['v_min'])
    mask[:26]=False
    mask[:,:52]=mask[:,268:]=False
    rows=mask.sum(axis=1)
    active=np.flatnonzero(rows>=9)
    if not len(active):
        return None
    # Prefer the widest connected band. A thin transverse stripe may split it.
    bands=np.split(active,np.flatnonzero(np.diff(active)>4)+1)
    band=max(bands,key=lambda b:rows[b].sum())
    if len(band)<3 or rows[band].sum()<55:
        return None
    return int(band[0]),int(band[-1])


def east_axis(a,last=None):
    # Ignore the horizontal shelf bars. The right edge of the main
    # longitudinal stripe continues straight at both left hand junctions.
    center=160. if last is None else last
    points=[]
    for j in range(4,14):
        y=a.rows[j][0]
        options=[]
        for l,r in a.raw_all[j]:
            if 7<=r-l+1<=70 and abs(r-.06*y-center)<32:
                options.append(r-.06*y)
        if options:
            points.append((y,max(options)))
    require(len(points)>=5 and points[-1][0]>=193,'no eastbound through stripe')
    x=float(np.median([p[1] for p in points]))
    valid=[(y,z) for y,z in points if abs(z-x)<12]
    require(len(valid)>=5 and valid[-1][0]-valid[0][0]>=48 and abs(x-160)<36
            and (last is None or abs(x-last)<13),'ambiguous eastbound stripe')
    # Require a real dark connection across the scan rows, even at a T.
    ys=np.arange(valid[0][0],valid[-1][0]+1)
    xs=np.rint(np.interp(ys,*zip(*valid))).astype(int)
    require(np.mean(a.line_mask[ys,xs]>0)>.94,'east stripe interrupted')
    return x


def east_left_joint(a,split):
    # Left spur diverges toward the horizon at J07, toward the chassis at J06.
    left=[]
    for y,row in a.rows[1:]:
        if any(124<x<196 for x in row):
            branch=[x for x in row if 10<x<135 and x+21<max(z for z in row if 124<z<196)]
            if branch:
                left.append((y,max(branch)))
    return any(0<y2-y1<=26 and (x2-x1)*(1 if split else -1)>8
               for (y1,x1),(y2,x2) in zip(left,left[1:]))


def east_start(frame,cfg):
    a=analyze(frame,cfg)
    x=east_axis(a)
    red=east_colors(frame,cfg,'red')
    yellow=east_colors(frame,cfg,'yellow')
    require(.23<a.patch_fracs['red']<.58 and red and 110<=red[0]<=163
            and red[1]>=225 and yellow and 28<=yellow[0]<62 and abs(x-160)<19,
            'not the confirmed red to yellow view')
    return x,east_left_joint(a,True)


def check_return(cam,cfg):
    cfg=east_cfg(cfg)
    if globals().get('YELLOW_OFFSET'):
        return check_offset(cam,cfg)
    if globals().get('CENTER_RETURN'):
        sample=[]
        prev,last=None,time.monotonic()
        for _ in range(7):
            prev,last=east_read(cam,last,prev)
            sample.append(center_start(prev,cfg))
        require(max(sample)-min(sample)<7,'unstable yellow view')
        return round(sum(sample)/len(sample),1)
    plan=EastPlan(cfg)
    prev,last=None,time.monotonic()
    xx=[]
    splits=0
    for _ in range(8):
        prev,last=east_read(cam,last,prev)
        x,split=east_start(prev,cfg)
        xx.append(x)
        splits+=int(split)
    require(splits>=3 and max(xx)-min(xx)<6,'unstable J07 approach')
    plan.red(0.)
    plan.split(0.)
    return round(sum(xx)/len(xx),1)


def east_curve(a):
    # Beyond yellow the bend is a distance landmark only. Do not turn into it.
    v=a.line_mask.copy()
    v[:40]=0
    _,labels,_,_=cv2.connectedComponentsWithStats(v)
    keys,cnt=np.unique(labels[222:,94:221],return_counts=True)
    valid=[key for key,n in zip(keys,cnt) if key and n>=55]
    if len(valid)!=1:
        return None
    arc=labels[:,54:93]==valid[0]
    widths=arc.sum(axis=0)
    good=(widths>=2)&(widths<=48)
    if good.sum()<16:
        return None
    ys=arc.argmax(axis=0)[good]
    return float(np.median(ys)) if np.ptp(ys)<40 else None


def run_return(cam,cfg,motors,frames,details):
    motors.stop()
    cfg=east_cfg(cfg)
    if globals().get('YELLOW_OFFSET'):
        return finish_offset(cam,cfg,motors,frames,details)
    if globals().get('CENTER_RETURN'):
        return east_center(cam,cfg,motors,frames,details)
    plan=EastPlan(cfg)
    follow=Follower(cfg)
    follow.reacquire()
    cal=SpeedCal(cfg,60.)
    tracker=PatchTracker(cfg)
    trace=[]
    events=[]
    prev=x=exit_u=arc0=None
    cmd=(0.,0.)
    u=travel=0.
    first_red=peak_red=peak_y=peak_bottom=0
    y0=None
    merge_hits=split_hits=absent=0
    arc_peak=0.
    measured=None
    limit=Limit(motors,25.)
    progress=last=limit.start
    try:
        while True:
            prev,now=east_read(cam,last,prev)
            dt,last=now-last,now
            require(limit.valid(),'return time limit')
            if not frames:
                east_start(prev,cfg)
            frames.append((now-limit.start,prev))
            u+=dt*(cmd[0]+cmd[1])/.6
            a=analyze(prev,cfg)
            red=east_colors(prev,cfg,'red')
            yellow=east_colors(prev,cfg,'yellow')
            require(all(v<.12 for k,v in a.patch_fracs.items() if k not in ('red','yellow')),
                    'unexpected patch on return')
            if not events:
                split_hits+=int(east_left_joint(a,True))
            color=tracker.update(a)
            if color=='red':
                require(not events,'repeated red')
                plan.red(0.)
                events.append('N03')
            if events==['N03']:
                split_hits+=int(east_left_joint(a,True))
                if split_hits>=2:
                    plan.split(0.)
                    events.append('J07')
            if events==['N03','J07'] and peak_red>195 and east_left_joint(a,False):
                merge_hits+=1
                if merge_hits>=3:
                    plan.merge(max(1.,travel))
                    events.append('J06')
            if color=='yellow':
                require(events==['N03','J07','J06'],'yellow without J06 merge')
                plan.yellow(travel)
                events.append('N06')
            require(color in (None,'yellow','red') and (len(events)>=2 or u<.45),
                    'unexpected eastbound observation')
            if red and red[0]>=100 and not plan.complete:
                if not first_red:
                    first_red=red[0]
                if red[0]>peak_red+2:
                    peak_red=red[0]
                    progress=now
            if yellow:
                top,bottom=yellow
                if y0 is None:
                    y0=top
                require(top>=peak_y-13 and (not peak_y or top<=peak_y+28),'yellow reference changed')
                if bottom>peak_bottom or top>peak_y:
                    progress=now
                peak_y=max(peak_y,top)
                peak_bottom=max(peak_bottom,bottom)
            if peak_red>=190 and a.patch_fracs['red']<.025 and exit_u is None:
                res=cal.update(a,u,cmd,'yellow')
                if res:
                    details['speed_observation']=res
                    if not res.get('reject') and 30<=cal.k<=175:
                        measured=float(cal.k)
            require(now-progress<1.65 or exit_u is not None,'no patch progress')
            require(not plan.complete or peak_y>=75,'unconfirmed yellow')
            if plan.complete and not yellow:
                require(peak_y>=218 and peak_bottom>=233 and a.patch_fracs['yellow']<.035,
                        'early yellow loss')
                absent+=1
                if absent>=3 and exit_u is None:
                    require(measured is not None,'yellow exit without speed measurement')
                    exit_u=u
                    progress=now
            else:
                absent=0
            if exit_u is not None:
                require(not yellow,'yellow reappeared')
                advance=(u-exit_u)*measured
                arc=east_curve(a)
                if arc is not None:
                    if arc0 is None:
                        arc0=arc_peak=arc
                    require(arc_peak-7<=arc<=arc_peak+18,'N06 bend jumped')
                    if arc>arc_peak:
                        progress=now
                        arc_peak=arc
                if advance>=185. or arc_peak>=158:
                    motors.stop()
                    return 'N06 center estimate; verify actual stop',round(travel,1)
                require(now-progress<.9 and (arc is not None or advance<55),'N06 bend lost')
                require(any(90<z<210 for _,row in a.rows[-3:] for z in row),'N06 near stripe lost')
                x=160.
                travel=max(travel,780.+advance)
            else:
                x=east_axis(a,x)
                if peak_red-first_red>=8 and first_red:
                    # This interpolation is display-only. The stop is driven by
                    # a real patch crossing, never by the configured 150 mm/s.
                    y=max(y0,peak_y)
                    ratio=(1./y0-1./y)/(1./y0-1./232.)
                    travel=max(travel,min(780.,780.*ratio))
            if not trace or now-limit.start-trace[-1][0]>.23:
                trace.append([round(now-limit.start,3),round(x,1),red,yellow,round(travel,1),arc_peak])
            if travel>0 and 'trial_frame' in globals():
                trial_frame(min(965.,travel))
            cmd=follow.command(x,320,dt)
            require(all(.15<=v<=.4 for v in cmd) and abs(cmd[0]-cmd[1])<.24,
                    'unsafe east steering')
            limit.send(*cmd)
    finally:
        limit.close()
        details.update(return_motion=bool(first_red and peak_red>=first_red+12 and len(frames)>=5),
                       return_trace=trace,route_events=events,yellow_exit=exit_u is not None,
                       measured_base_mm_s=measured,display_mm=round(travel,1),
                       offset_mm=round((u-exit_u)*measured,1) if exit_u is not None else None,
                       elapsed_s=round(time.monotonic()-limit.start,3))


def yellow_axis(a,last=None):
    # Use the uninterrupted left boundary through the right shelf tee.
    # Only an actual dark stripe can contribute, including when offset.
    points=[]
    for j in range(5,14):
        y=a.rows[j][0]
        cand=[l+.06*y for l,r in a.raw_all[j] if 8<=r-l+1<=215
              and 83<l+.06*y<237 and (last is None or abs(l+.06*y-last)<36)]
        if len(cand)==1:
            points.append((y,cand[0]))
    require(len(points)>=6,'yellow through stripe missing')
    xx=np.array([x for y,x in points])
    yy=np.array([y for y,x in points])
    require(yy[-1]-yy[0]>=61 and np.max(np.abs(np.diff(xx)))<=13
            and np.ptp(xx)<38,'yellow through stripe discontinuous')
    ys=np.arange(yy[0],yy[-1]+1)
    xs=np.rint(np.interp(ys,yy,xx)).astype(int)
    require(np.mean(a.line_mask[ys,xs]>0)>.95,'gap at yellow tee')
    x=float(np.interp(165,yy,xx))
    require(100<x<220 and (last is None or abs(x-last)<13),'yellow tracking offset')
    return x


def center_start(frame,cfg):
    graph=EastPlan(cfg).nav.m
    require(graph.spur_side_at('N06','r')=='right','wrong N06 direction')
    a=analyze(frame,cfg)
    edge=east_colors(frame,cfg,'yellow')
    x=yellow_axis(a)
    require(edge and 90<=edge[0]<=127 and 178<=edge[1]<=227
            and .15<=a.patch_fracs['yellow']<=.41 and 103<=x<=177,
            'not the stopped yellow approach')
    return x


def east_center(cam,cfg,motors,frames,details):
    cfg=dict(cfg,follow=dict(cfg['follow'],kp=.205,kd=.006),
             speedcal=dict(cfg['speedcal'],rows=10,row_top=.86,row_bottom=.98))
    follow=Follower(cfg)
    follow.reacquire()
    cal=SpeedCal(cfg,60.)
    cmd=(0.,0.)
    prev=x=exit_u=measured=None
    peak=bottom=count=0
    u=arc_peak=0.
    travel=595.9
    trace=[]
    origin=None
    limit=Limit(motors,12.)
    last=progress=limit.start
    try:
        while True:
            prev,now=east_read(cam,last,prev)
            dt,last=now-last,now
            require(limit.valid(),'N06 time limit')
            frames.append((now-limit.start,prev))
            if origin is None:
                center_start(prev,cfg)
                origin=east_colors(prev,cfg,'yellow')[0]
            u+=dt*(cmd[0]+cmd[1])/.6
            a=analyze(prev,cfg)
            band=east_colors(prev,cfg,'yellow')
            require(all(v<.12 for k,v in a.patch_fracs.items() if k!='yellow'),'unexpected colour')
            if exit_u is None:
                result=cal.update(a,u,cmd,'yellow')
                if result:
                    details['speed_observation']=result
                    if not result.get('reject') and 28<=cal.k<=165:
                        measured=float(cal.k)
                if band:
                    top,b=band
                    require(top>=peak-10 and (not peak or top<=peak+24) and b>=bottom-10,
                            'yellow edge jumped')
                    if top>peak or b>bottom:
                        progress=now
                    peak,bottom=max(top,peak),max(b,bottom)
                    count=0
                    travel=595.9+184.1*min(1.,(1./origin-1./peak)/(1./origin-1./236.))
                else:
                    require(peak>=216 and bottom>=233 and a.patch_fracs['yellow']<.03,
                            'premature yellow loss')
                    count+=1
                    if count>=4:
                        if measured is None:
                            crossing=crossing_speed(trace)
                            if crossing is not None:
                                details['crossing']=crossing
                                measured=crossing['mm_s']
                        require(measured is not None,'speed observation unavailable')
                        exit_u=u
                        progress=now
                x=yellow_axis(a,x)
                aim=x
            else:
                require(not band,'yellow returned')
                offset=measured*(u-exit_u)
                arc=east_curve(a)
                if arc is not None:
                    require(not arc_peak or arc_peak-7<=arc<=arc_peak+20,'N06 bend shift')
                    if arc>arc_peak:
                        arc_peak=arc
                        progress=now
                travel=min(965.,780.+offset)
                if offset>=185. or arc_peak>=158:
                    motors.stop()
                    return 'N06 center estimate; verify actual stop',round(travel,1)
                require(any(85<z<231 for _,row in a.rows[-3:] for z in row),
                        'near stripe lost at N06')
                # Do not steer into the curve beyond the destination.
                aim=160.
            require(now-progress<.9,'N06 progress lost')
            if not trace or now-limit.start-trace[-1][0]>.12:
                trace.append([round(now-limit.start,3),round(aim,1),band,round(travel,1),arc_peak])
            if peak-origin>=4 and 'trial_frame' in globals():
                trial_frame(travel)
            cmd=follow.command(aim,320,dt)
            require(all(.135<=v<=.39 for v in cmd) and abs(cmd[0]-cmd[1])<.22,'unsafe center steering')
            limit.send(*cmd)
    finally:
        limit.close()
        details.update(return_motion=bool(origin and peak-origin>=10 and len(frames)>=5),
                       return_trace=trace,route_events=['N06'] if peak else [],
                       yellow_exit=exit_u is not None,measured_base_mm_s=measured,
                       offset_mm=round((u-exit_u)*measured,1) if exit_u is not None else None,
                       display_mm=round(travel,1),elapsed_s=round(time.monotonic()-limit.start,3))


def offset_view(frame,cfg):
    a=analyze(frame,cfg)
    require(max(a.patch_fracs.values())<.05 and east_colors(frame,cfg,'yellow') is None,
            'patch in view after exit')
    arc=east_curve(a)
    require(arc is not None and 61<=arc<=169,'outgoing curve unclear')
    # Use only the forward continuation up to the bend. The visible bend
    # is used as an independent indication that the floor keeps moving.
    stem=[]
    for y,row in a.rows[-4:]:
        near=[v for v in row if 84<=v<=213]
        require(len(near)==1,'no unique near stripe')
        stem.append(near[0])
    require(max(stem)-min(stem)<24,'N06 through line lost')
    return float(np.mean(stem)),arc


def check_offset(cam,cfg):
    prev,last=None,time.monotonic()
    sample=[]
    for _ in range(7):
        prev,last=east_read(cam,last,prev)
        sample.append(offset_view(prev,cfg))
    x,arc=np.mean(sample,axis=0)
    require(np.ptp(sample,axis=0).max()<6 and 112<x<153 and 75<arc<99,
            'changed N06 offset view')
    return round(float(x),1)


def finish_offset(cam,cfg,motors,frames,details):
    mm,rate=YELLOW_OFFSET
    require(mm in (110,185) and rate==36.42,'unknown N06 offset profile')
    limit=Limit(motors,min(5.4,mm/rate+.25))
    start=peak=stamp=prev=None
    last=progress=limit.start
    trace=[]
    distance=0.
    try:
        while True:
            prev,now=east_read(cam,last,prev)
            last=now
            frames.append((now-limit.start,prev))
            x,arc=offset_view(prev,cfg)
            if start is None:
                require(112<x<153 and 75<arc<99,'changed starting stripe')
                start=peak=arc
            require(peak-6<=arc<=peak+12,'N06 curve jumped')
            if arc>peak:
                progress=now
                peak=arc
            require(now-progress<.85,'stalled N06 reference')
            if stamp is not None:
                distance=rate*(now-stamp)
            if not trace or now-limit.start-trace[-1][0]>.10:
                trace.append((round(now-limit.start,3),x,arc,round(distance,1)))
            if peak-start>=2 and 'trial_frame' in globals():
                trial_frame(min(965.,965.-mm+distance))
            if distance>=mm or arc>=151:
                motors.stop()
                return 'N06 offset stop; verify actual position',round(distance,1)
            # Match the mean output during the measured 150 mm crossing.
            # Reduce steering near the corner. Never follow it around.
            turn=max(-.035,min(.035,(x-160.)*.001)) if arc<108 else 0.
            if stamp is None:
                stamp=time.monotonic()
            limit.send(.271+turn,.271-turn)
    finally:
        limit.close()
        details.update(return_motion=bool(start and peak-start>=5),return_trace=trace,
                       offset_mm=round(distance,1),goal_mm=mm,measured_mm_s=rate,
                       reference='27B yellow crossing',elapsed_s=round(time.monotonic()-limit.start,3))
