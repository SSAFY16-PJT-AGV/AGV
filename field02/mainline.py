"""One supervised, on-board N06 to N03 trip. No shelf turn or arm motion."""
import math
import time
import numpy as np

from agv.nav import NavMap, Navigator
from agv.runner import ExploreRunner
from agv.tools import drive_02

if 'PatchExit' not in globals():
    from agv.patch_exit import PatchExit
if __name__ != '__main__':
    from field02.approach import Limit, TrialLog, require


ROUTE_03 = ['N06', 'J06', 'J07', 'N03']


def make_runner(cfg):
    graph = NavMap.load(drive_02.MAP)
    require(graph.by_color['red']=='N03' and graph.by_color['yellow']=='N06'
            and graph.nodes['J06']['branches']['left']=='E8'
            and all((graph.edges[k]['from'], graph.edges[k]['to'])==(u,v)
                    and not graph.edges[k]['spur'] for k,u,v in
                    zip(('E7','E8','E9'),ROUTE_03,ROUTE_03[1:])), 'wrong mainline map')
    nav = Navigator(graph, start='J06', start_dir='f', stop_offset_mm=75.)
    nav.set_route(list(ROUTE_03))
    require(nav.where()['next_node']=='J06' and nav.target=='N03', 'N03 not selected')
    # The one-shot supervisor below owns the stop, including the original map limit.
    config = dict(cfg, patch=dict(cfg['patch'],stop_on_exit=False),
                  line=dict(cfg['line'],v_split=.42),
                  follow=dict(cfg['follow'],max_cmd=.42,kd=.02))
    runner = ExploreRunner(config,TrialLog(),mode='drive',explorer=nav,
                           robot_id='physical-2',speed_mm_s=cfg['robot']['speed_mm_s'])
    runner.follow.reacquire()
    return runner


def run_route(cam,cfg,motors,frames,details):
    motors.stop()
    r = make_runner(cfg)
    exit_check = None
    offset = None
    limit = Limit(motors,6.5)
    last = limit.start
    prev = None
    try:
        while True:
            frame = cam.read()
            now = time.monotonic()
            dt = now-last
            last = now
            require(0 < dt < .15 and limit.valid(), 'camera gap or route timeout')
            require(isinstance(frame,np.ndarray) and frame.shape==(240,320,3)
                    and frame.dtype==np.uint8 and (prev is None or not np.array_equal(frame,prev)),
                    'invalid or frozen camera')
            prev = frame.copy()
            frames.append((now-limit.start,prev))
            pair = r.step(frame,dt)
            a = r.last_an
            where = r.ex.where() or {}
            require(not r.finished and r.state=='follow' and not r.stall.stalled
                    and not r.search_side and r.lost_s==0 and not r.v_plan
                    and not r.ex.spur and not r.crossing, 'navigation guard')
            require(r.ex.route==ROUTE_03 and not r.ex.relocalized
                    and where.get('edge') in ('E7','E8','E9','E10')
                    and where.get('candidates')==1
                    and (where.get('known') or where.get('edge')=='E7')
                    and where.get('dir')=='fwd' and r.choice in (None,'left'),
                    'unexpected route or split')
            require(r.odo < 900 and r.t < 6.5, 'mainline distance limit')
            require(any(row[1] for row in a.rows[a.ctrl_idx:]) and r.follow.last_x is not None
                    and abs(r.follow.last_x-a.w/2.) < 68, 'mainline lost')
            require(all(math.isfinite(v) and 0 < v <= .45 for v in pair)
                    and abs(pair[0]-pair[1]) <= .30, 'unsafe steering')
            require(not any(v >= cfg['patch']['on_frac'] for k,v in a.patch_fracs.items()
                            if k!='red'), 'unexpected patch')
            request = r._stop_req
            if request is not None:
                require(request.get('node')=='N03' and request.get('reason')=='nav_arrived'
                        and r.odo < request.get('pos',0), 'unexpected stop request')
                if exit_check is None:
                    require(r.patch.active=='red' and where.get('edge')!='E7'
                            and any(e['type']=='split' and e.get('choice')=='left'
                                    for e in r.log.events), 'missing red destination or J06')
                    # Reduce motion between frames at the shelf tee. Keep
                    # the original speed reference for the team's odometry.
                    r.follow.c = dict(r.follow.c,base_speed=.21)
                    exit_check = PatchExit.for_node(cfg,r.ex.m,'N03',direction='f')
            elif exit_check is not None:
                raise RuntimeError('lost red stop request')
            if exit_check is not None and offset is None:
                state = exit_check.update(frame,analysis=a)
                require(state!='blocked',exit_check.reason)
                if state=='observe':
                    limit.send(0.,0.)
                    r.last_cmd = (0.,0.)
                    continue
                if state=='hold':
                    limit.send(0.,0.)
                    r.last_cmd = (0.,0.)
                    while state=='hold':
                        f = cam.read()
                        now = time.monotonic()
                        require(0 < now-last < .15 and limit.valid(),'red confirmation gap')
                        last = now
                        state = exit_check.update(f)
                        require(state in ('hold','arrived'),exit_check.reason)
                        prev = f.copy()
                        limit.send(0.,0.)
                    require(state=='arrived' and not r.choice, 'red exit unconfirmed')
                    offset = (r.odo,now)
                    r.follow.c = r.cfg['follow']
                    r.follow.reacquire()
                    continue
            if offset is not None:
                if a.patch_fracs.get('blue',0.) >= .04:
                    return 'red_exit_next_blue_stop',round(r.odo,1)
                require(max(a.patch_fracs.values()) < .04 and not r.choice
                        and len(a.rows[a.ctrl_idx][1])==1 and abs(pair[0]-pair[1]) < .2,
                        'unclear line after red')
                # On N06, the front, not the track centre, reached the
                # near edge at image exit. Never exceed the map's stop plan.
                if r.odo-offset[0] >= 150.-1. or request['pos']-r.odo <= 10.:
                    return 'red_exit_offset',round(r.odo,1)
                require(now-offset[1] < 1.20,'red offset limit')
            limit.send(*pair)
    finally:
        limit.close()
        if offset is not None and r.pending is not None:
            r._flush_pending()
        details.update(route=ROUTE_03,nominal_mm=round(r.odo,1),
                       red_exit=offset is not None,red_motion=bool(exit_check and exit_check.movement_detected),
                       last_node=(r.ex.where() or {}).get('last_node'),
                       route_events=[e['type'] for e in r.log.events if e['type'] in
                                     ('split','merge','tee','patch','cross')][:15])
