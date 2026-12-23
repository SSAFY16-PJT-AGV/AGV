"""One straight continuation from the photographed stop beyond the J06 split."""
import time

import cv2
import numpy as np

from agv.linecam import analyze

if __name__ != '__main__':
    from agv.patch_exit import PatchExit
    from field02.approach import Limit, require
    from field02.mainline import make_runner, ROUTE_03


def red_view(frame, cfg):
    # The team's normal stop ROI begins at y=132. Follow the same red ink
    # above it to check real progress towards the already visible N03.
    h, s, v = cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV))
    p = cfg['patch']
    red = np.zeros_like(h,dtype=bool)
    for lo, hi in p['colors']['red']:
        red |= (lo <= h) & (h <= hi)
    red &= (s >= p['s_min']) & (v >= p['v_min'])
    red[:38] = False
    red[:,:40] = red[:,280:] = False
    rows = red.sum(axis=1)
    rows[rows < 18] = 0
    area = int(rows.sum())
    require(area >= 380,'red patch no longer visible')
    top, bottom = np.searchsorted(rows.cumsum(), area*np.array([.05,.95])).tolist()
    cols = red[top:bottom+1].sum(axis=0)
    left, right = np.searchsorted(cols.cumsum(),cols.sum()*np.array([.05,.95])).tolist()
    require(right-left >= 36 and abs(left+right-320) < 108 and bottom-top >= 7,
            'red patch shape or bearing')
    return top,bottom,area


def check_03(cam,cfg):
    base = dict(cfg,line=dict(cfg['line'],v_split=.42))
    xs, ys, old = [], [], None
    last = time.monotonic()
    for _ in range(8):
        frame = cam.read()
        now = time.monotonic()
        require(0 < now-last < .15 and isinstance(frame,np.ndarray)
                and frame.shape==(240,320,3) and frame.dtype==np.uint8
                and (old is None or not np.array_equal(frame,old)), 'invalid stationary view')
        old,last = frame.copy(),now
        top,bottom,area = red_view(frame,cfg)
        require(56<=top<=86 and 76<=bottom<=112 and 700<=area<=2200,
                'N03 view changed since prior stop')
        a=analyze(frame,base)
        rows=a.rows[a.ctrl_idx-2:a.ctrl_idx+3]
        require(all(len(row)==1 and abs(row[0]-165.5)<16 for y,row in rows)
                and max(a.patch_fracs.values())<.04, 'not aligned at intermediate stop')
        xs.append(rows[2][1][0])
        ys.append(bottom)
    require(max(xs)-min(xs)<6 and max(ys)-min(ys)<6,'unstable stationary view')
    return round(sum(xs)/len(xs),1)


def restore_03(cfg):
    # Restore the sole confirmed 21 split, not a new visit. Starting at
    # J07 alone would leave two possible incoming edges (E8 and E13).
    # The first two views suggest roughly 300 mm in 6 base-speed seconds.
    # A provisional speed prior changes odometry only, never motor power.
    profile=dict(cfg,robot=dict(cfg['robot'],speed_mm_s=60.),
                 speedcal=dict(cfg['speedcal'],row_top=.56))
    r=make_runner(profile)
    require(r.ex.choose_split(0.)=='left','J06 decision changed')
    r.ex.on_split('left',0.)
    pos=r.ex.where()
    require(pos['known'] and pos['candidates']==1 and pos['edge']=='E8'
            and pos['next_node']=='J07' and r.ex.target=='N03' and not r.ex.pop_stop(),
            'ambiguous J06 continuation')
    return r


def continue_03(cam,cfg,motors,frames,details):
    motors.stop()
    r=restore_03(cfg)
    graph=r.ex.m
    detector=PatchExit.for_node(cfg,graph,'N03',direction='f')
    active=False
    advance=None
    prev=None
    last_cmd=(0.,0.)
    high=0
    before=None
    observed=[]
    odo=0.
    limit=Limit(motors,9.5)
    last=progress=limit.start
    try:
        while True:
            f=cam.read()
            now=time.monotonic()
            dt=now-last
            last=now
            require(0<dt<.15 and limit.valid(),'camera gap or continuation timeout')
            require(isinstance(f,np.ndarray) and f.shape==(240,320,3) and f.dtype==np.uint8
                    and (prev is None or not np.array_equal(f,prev)), 'invalid or frozen view')
            prev=f.copy()
            frames.append((now-limit.start,prev))
            pair=r.step(f,dt)
            a=r.last_an
            pos=r.ex.where() or {}
            odo=r.odo
            require(r.state=='follow' and not r.finished and not r.stall.stalled
                    and not r.search_side and not r.lost_s and not r.v_plan and not r.ex.spur
                    and not r.crossing and not r.choice, 'team navigation stopped or turn requested')
            require(r.ex.route==ROUTE_03 and not r.ex.relocalized and pos.get('known')
                    and pos.get('candidates')==1 and pos.get('dir')=='fwd'
                    and pos.get('edge') in ('E8','E9','E10'), 'unexpected route change')
            require(odo<600. and (active or now-limit.start<6.5),'continuation limit')
            request=r._stop_req
            if request is not None:
                require(request.get('node')=='N03' and request.get('reason')=='nav_arrived'
                        and odo<request.get('pos',0.), 'unexpected destination request')
            elif active:
                raise RuntimeError('lost N03 stop request')
            require(not any(v>=cfg['patch']['on_frac'] for k,v in a.patch_fracs.items()
                            if k!='red'), 'unexpected patch')
            if not active:
                top,bottom,area=red_view(f,cfg)
                if before is None:
                    require(56<=top<=86 and 76<=bottom<=112 and 700<=area<=2200,
                            'starting red patch changed')
                else:
                    require(-9<=bottom-before<=24,'red patch jumped')
                before=bottom
                if bottom>=high+3:
                    observed.append((round(now-limit.start,3),bottom,area))
                    high,progress=bottom,now
                require(now-progress<1.0,'no forward visual progress')
                if request is not None:
                    require(r.patch.active=='red','wrong patch')
                    require(len(observed)>=5 and high>170,'red approach not confirmed')
                    active=True
                else:
                    require(bottom<232 or a.patch_fracs['red']>=cfg['patch']['on_frac'],
                            'red too weak in stop zone')
            if active and advance is None:
                state=detector.update(f,analysis=a)
                require(state!='blocked',detector.reason)
                if state in ('observe','hold','arrived'):
                    last_cmd=(0.,0.)
                    limit.send(*last_cmd)
                    r.last_cmd=last_cmd
                    r._sent=last_cmd
                    if state=='arrived':
                        advance=(now,odo)
                        r.follow.reacquire()
                    continue
            if advance is not None:
                if a.patch_fracs.get('blue',0.)>=.04:
                    return 'red_exit_next_blue_stop',round(odo,1)
                if odo-advance[1]>=149 or now-advance[0]>=1.20 or request['pos']-odo<10:
                    return 'red_exit_offset_stop',round(odo,1)
                require(max(a.patch_fracs.values())<.04 and len(a.rows[a.ctrl_idx][1])==1,
                        'unclear line after red')
            # The only through stripe runs under the camera. Do not follow the
            # curved merging branch on the right or the left shelf spur.
            near=a.rows[a.ctrl_idx-2:]
            centres=[x for _,row in near for x in row if abs(x-160)<42]
            require(len(centres)>=3 and any(abs(x-160)<42 for _,r in near[2:] for x in r),
                    'through line missing')
            x=r.follow.last_x
            require(x is not None and abs(x-160.)<42 and abs(x-np.median(centres))<19,
                    'through line ambiguous')
            last_cmd=pair
            require(all(.10<=v<=.42 for v in last_cmd) and abs(last_cmd[0]-last_cmd[1])<.20,
                    'unsafe continuation steering')
            limit.send(*last_cmd)
    finally:
        limit.close()
        if r.pending is not None and advance is not None:
            r._flush_pending()
        details.update(route=ROUTE_03,restored_edge='E8',last_node=(r.ex.where() or {}).get('last_node'),
                       route_events=[e['type'] for e in r.log.events if e['type'] in
                                     ('split','merge','tee','patch','cross')][:15],
                       elapsed_s=round(time.monotonic()-limit.start,3),
                       speed_cal=r.cal.last,nominal_mm=round(odo,1),red_exit=advance is not None,
                       red_motion=bool(detector.movement_detected or
                           (len(observed)>=5 and high-observed[0][1]>=15
                            and observed[-1][2]>1.15*observed[0][2])),
                       red_progress=observed,exit_reason=detector.reason)
