"""2호기 전용. 정해진 경로를 한 번만 주행하고 각 패치에서 정지한다."""
import fcntl
import json
import signal
import sys
import time
import threading
from collections import deque
from pathlib import Path

from survey02 import read, save
import survey_start02 as drive

HOME=Path(__file__).resolve().parent
SHARED=[['N04','N05'],['N05','N08'],['N08','N06']]
SHORT=SHARED+[['N06','J06','J03','N04']]
FULL=SHARED+[['N06','J06','J07','N03'],['N03','N02'],['N02','N07'],
             ['N07','N01'],['N01','J02','J03','N04']]


def check(ok,message):
    if not ok:
        raise RuntimeError(message)


def stop_info(d,path,expected,config):
    plan=read(d/'arrive-plan.json')
    events=[json.loads(s) for s in (d/'events.jsonl').read_text(encoding='utf-8').splitlines()]
    end=events[-1]
    status=end.get('explorer') or {}
    loc=status.get('where') or {}
    goal=path[-1]
    color=config['patches'][goal][1]
    check(plan['route']==path and plan.get('survey') and not plan.get('resume')
          and any(e.get('msg')=='nav_target' and e.get('route')==path for e in events)
          and plan['tilt_ticks']==758 and events[0].get('robot')=='physical-2'
          and events[0].get('map_hint')==config['map_id'] and events[0]['mode']=='drive'
          and end['type']=='end' and end['reason']=='nav_arrived' and status.get('final')==goal
          and loc.get('known') and loc['last_node']==goal and loc['next_node']==expected
          and not status.get('spur') and status.get('relocalized')==0
          and not any(e['type']=='gap' or e.get('msg') in ('nav_off_route','nav_relocalized','hold')
                      for e in events),'stop or route unconfirmed: '+goal)
    check([e.get('color') for e in events if e['type']=='patch' and e.get('color')!=plan['origin_color']]
          ==[color],'unexpected patch sequence')
    if len(path)==4:
        side='right' if path==SHORT[-1] else 'left'
        check(any(e.get('msg')=='nav_choice' and e.get('choice')==side
                  and any(i[-1]==path[1] for i in e.get('interps',[])) for e in events)
              and [e.get('choice') for e in events if e['type']=='split']==[side],
              'junction unconfirmed')
    if path==SHORT[-1]:
        check([e.get('msg') for e in events if e.get('msg') in
              ('E14_pivot','E14_aligned','E14_N04_reference')]==
              ['E14_pivot','E14_aligned','E14_N04_reference'] and plan.get('survey_extra_s')==1.5,
              'E14 reference not verified')
    extras=[e for e in events if e.get('msg') in ('survey_extra_start','survey_extra_end')]
    check(len(extras)==2 and extras[0]['msg']=='survey_extra_start' and extras[1]['msg']=='survey_extra_end'
          and all(e.get('node')==goal for e in extras) and extras[0]['seconds']==plan['survey_extra_s']
          and abs(extras[1]['elapsed_s']-extras[0]['seconds'])<.10,'arrival timing not verified')
    with (d/'steering.jsonl').open(encoding='utf-8') as f:
        tail=[json.loads(s) for s in deque(f,maxlen=4)]
    check(len(tail)==4 and tail[-1]['left']==tail[-1]['right']==0
          and all(not t['split'] and not t['lost_s'] and not t['choice'] and
                  t['patch'] in (None,color) for t in tail),'final frames unconfirmed')
    points=[r['decision']['target'] for r in tail if r.get('decision')
            and not r['decision']['uncertain'] and r['decision'].get('target') is not None]
    check(len(points)>=3 and max(points)-min(points)<=18 and abs(points[-1]-160)<=64,
          'no stable departure reference')
    return dict(run=d.name,path=path,goal=goal,elapsed_s=round(end['ts']-events[0]['ts'],3),
                extra_s=extras[-1]['elapsed_s'],x=points[-1],stop=end['reason'])


class Guard:
    """명령이 갱신되지 않으면 즉시 정지 상태로 고정하고 다음 구간도 취소한다."""
    def __init__(self,base):
        self.base=base
        self.driver=base.driver
        self.lock=threading.RLock()
        self.deadline=None
        self.stopped=None
        self.expired=False
        self.end=threading.Event()
        self.worker=threading.Thread(target=self.watch,daemon=True)
        self.worker.start()

    def watch(self):
        while not self.end.wait(.01):
            with self.lock:
                if self.deadline is not None and time.monotonic()>=self.deadline:
                    self.expired=True
                    self.stop()

    def stop(self):
        with self.lock:
            self.base.stop()
            if self.deadline is not None:
                self.stopped=time.monotonic()
            self.deadline=None

    def set(self,l,r):
        with self.lock:
            if not l and not r:
                self.stop()
                return
            now=time.monotonic()
            if self.expired or (self.deadline is not None and now>=self.deadline):
                self.expired=True
                self.stop()
                raise RuntimeError('motor update timeout')
            self.deadline=now+.20
            self.base.set(l,r)


class Stream:
    def __init__(self,cam):
        self.cam=cam

    def read(self):
        return self.cam.read()

    def close(self):
        # 구간 사이에 카메라를 버리지 않는다. 종료·실패 때 바깥 finally에서 해제한다.
        pass


class Circuit:
    def __init__(self,name):
        self.name=name
        self.paths=SHORT if name=='short' else FULL
        self.config=read(HOME/'patches02.json')
        self.index=0
        self.last_x=None
        self.authorized=False
        self.cancelled=False
        self.stream=self.base=None
        self.earliest=0.
        self.session=time.strftime('%Y%m%d-%H%M%S-')+name
        self.folder=HOME/'circuit-runs'/self.session
        self.report=dict(session=self.session,robot='physical-2',paths=self.paths,
                         pause_s=3.,legs=[],complete=False,physical_confirmation=False)
        self.open=drive.explore.open_camera
        self.make=drive.explore.make_motors

    def arguments(self):
        args=['arrive',self.path[-1],'--start',self.path[0],'--via',self.path[1],'--visit']
        return args+(['--j02-memory'] if self.path==FULL[-1] else [])

    def camera(self,spec,cfg):
        if self.stream is None:
            self.stream=Stream(self.open(spec,cfg))
        # 첫 0.5초 이상은 원래 출발 확인 루프에서 최신 프레임을 받는다.
        while time.monotonic()<self.earliest-.5:
            check(self.stream.read() is not None,'camera stopped during pause')
        return self.stream

    def motors(self,config):
        check(self.authorized and not self.cancelled and time.monotonic()>=self.earliest,'restart not authorized')
        if self.index:
            wait=time.monotonic()-self.stopped
            check(wait<6.,'restart window expired')
            self.report['legs'][-1]['pause_actual_s']=round(wait,3)
        if self.base is None:
            self.base=Guard(self.make(config))
        self.base.stop()
        return self.base

    def save(self):
        save(self.folder/'result.json',self.report)

    def cancel(self,*args):
        self.cancelled=True
        self.authorized=False
        raise KeyboardInterrupt()

    def prerequisite(self):
        visits=read(HOME/'visits-02.json')
        check(visits['robot']=='physical-2' and visits['map']==read(HOME/'full-map02.json')['map_sha256'],
              'vehicle or map mismatch')
        ref=next((v for v in reversed(visits['visits']) if v.get('route')==SHORT[-1]
                  and v.get('continuous') and v.get('camera_ticks')==758
                  and v.get('physical_confirmation') in ('on_patch','center')),None)
        check(ref and Path(ref['run']).name==ref['run'],'no confirmed E14 stop')
        self.report['baseline']=stop_info(HOME/'survey-runs'/ref['run'],SHORT[-1],'N05',self.config)
        if self.name=='full':
            proofs=sorted((HOME/'circuit-runs').glob('*-short/result.json'))
            prev=read(proofs[-1]) if proofs else {}
            check(prev.get('complete') and prev.get('physical_confirmation') and prev.get('paths')==SHORT
                  and len(prev['legs'])==len(SHORT),'short circuit not confirmed')
            self.report['short']=prev['session']

    def run(self):
        self.prerequisite()
        for sig in (signal.SIGINT,signal.SIGHUP,signal.SIGTERM):
            signal.signal(sig,self.cancel)
        self.folder.mkdir(parents=True,exist_ok=False)
        self.save()
        exp=drive.explore
        original=exp.ExploreRunner,exp.open_camera,exp.make_motors
        try:
            print(self.name.upper(),'N04 -> '+' -> '.join(p[-1] for p in self.paths),flush=True)
            print('AUTO RESTART after 3s and live confirmation. Ctrl+C cancels the whole loop.',flush=True)
            for self.index,self.path in enumerate(self.paths):
                check(not self.cancelled,'cancelled')
                self.out=None
                self.report['current']=self.path
                self.save()
                print('LEG',self.index+1,' '.join(self.path),flush=True)
                try:
                    rc=drive.main(self)
                finally:
                    exp.ExploreRunner,exp.open_camera,exp.make_motors=original
                    if self.base:
                        self.base.stop()
                    self.stopped=(self.base.stopped if self.base else None)
                    if self.out:
                        self.report['last_run']=self.out.name
                check(rc==0 and not self.cancelled and self.out is not None and self.base and
                      not self.base.expired and self.stopped is not None,'no automatic restart after stop')
                expected=self.paths[(self.index+1)%len(self.paths)][1]
                leg=stop_info(self.out,self.path,expected,self.config)
                self.last_x=leg['x']
                self.report['legs'].append(leg)
                self.save()
                if self.index+1<len(self.paths):
                    self.earliest=self.stopped+3.
                    print('PAUSE',leg['goal'],'3s - automatic restart, keep clear',flush=True)
            self.report['complete']=True
            print('LOOP STOPPED N04',self.session,flush=True)
        finally:
            self.authorized=False
            try:
                if self.base:
                    self.base.stop()
                    self.base.end.set()
            finally:
                if self.stream:
                    self.stream.cam.close()
                self.save()
        if self.report['complete'] and not self.cancelled:
            print('All stops verified on site, back on purple? Type N04 or Enter to leave unconfirmed:',flush=True)
            self.report['physical_confirmation']=sys.stdin.buffer.readline(32).strip().upper()==b'N04'
            self.save()
            print('SAVED',self.session,'confirmed',self.report['physical_confirmation'],flush=True)


def main():
    if len(sys.argv)!=2 or sys.argv[1] not in ('short','full') or not sys.stdin.isatty():
        sys.exit('loop02.py short | full   (N04 facing N05)')
    for sig in (signal.SIGINT,signal.SIGHUP,signal.SIGTERM):
        signal.signal(sig,drive.interrupt)
    with (HOME/'survey.lock').open('a') as survey, (HOME/'drive.lock').open('a') as lock:
        for handle in (survey,lock):
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        Circuit(sys.argv[1]).run()


if __name__=='__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('STOP: cancelled')
    except Exception as exc:
        sys.exit('STOP: '+str(exc))
