"""Single gripper release candidate, not physically validated; no I/O on import.

Opening is a real command. Operator support and measured geometry reports are
not proof of support or clearance. Camera receive times are not exposures.
The SDK does not provide temperature. Calls can block; neither timeout nor a
position hold guarantees physical stop. No torque is switched. A failed write
can leave its prior goal active and effect unknown. Do not auto-start.
"""
import hashlib
import math
import threading
import time


class _Abort(BaseException):
    def __init__(self,status,detail=''): self.status,self.detail=status,detail


def run_release(sdk,stop,*,capture,sink,support_observed,expected_axes,open_target,
        measured_grip_bounds,max_open_step,exclusive_port_confirmed,
        frame_max_age,phase_timeout,max_drive,explicit_start=False,supervisor=None,
        clock=time.monotonic,sleep=time.sleep,axis5_tolerance=1,axis5_observed_range=None,
        observation_mode='dual'):
    phase='preflight';deadline=None;axis=None;goal=None;attempted=False;baseline=None
    camera_last_sample={}
    _open_only_332=True
    def result(status,detail='',hold='not attempted'):
        return dict(status=status,phase=phase,detail=detail,hold=hold,
                    motion_command_attempted=attempted,active_axis=axis,active_goal=goal,
                    release_verified=False,support_verified=False,clearance_verified=False,
                    physical_stop_verified=False,physical_path_verified=False,
                    temperature_unavailable=True,exposure_freshness='unknown')
    if (explicit_start is not True or support_observed is not True or exclusive_port_confirmed is not True or
            getattr(getattr(sdk,'port',None),'is_open',False) is not True or not isinstance(stop,threading.Event) or
            not all(callable(x) for x in (capture,sink,clock,sleep)) or
            observation_mode not in ('dual','onboard') or
            (supervisor is not None and not callable(supervisor)) or
            not isinstance(expected_axes,dict) or set(expected_axes)!={1,2,3,4,5} or
            any(not isinstance(expected_axes[i],dict) or any(type(expected_axes[i].get(k)) is not int or
                not 0<=expected_axes[i][k]<=1023 for k in ('position','goal')) for i in range(1,6)) or
            type(axis5_tolerance) is not int or not 0<=axis5_tolerance<=4 or
            (axis5_observed_range is not None and
             (not isinstance(axis5_observed_range,(tuple,list)) or len(axis5_observed_range)!=2 or
              any(type(x) is not int for x in axis5_observed_range) or
              not 0<=axis5_observed_range[0]<=expected_axes[5]['position']<=axis5_observed_range[1]<=1023)) or
            not isinstance(measured_grip_bounds,(tuple,list)) or len(measured_grip_bounds)!=2 or
            any(type(x) is not int for x in measured_grip_bounds) or
            not 0<=measured_grip_bounds[0]<measured_grip_bounds[1]<=1023 or
            type(open_target) is not int or not measured_grip_bounds[0]<=open_target<=measured_grip_bounds[1] or
            not measured_grip_bounds[0]<=expected_axes[4]['position']<open_target or
            type(max_open_step) is not int or not 1<=max_open_step<=100 or
            open_target-expected_axes[4]['position']>max_open_step or
            any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) or x<=0
                for x in (frame_max_age,phase_timeout,max_drive)) or
            frame_max_age>2.5 or
            phase_timeout>6 or max_drive>300):
        return result('precondition_failed','operator support report, limits and supervisor required')
    expected_axes={i:dict(expected_axes[i]) for i in range(1,6)}
    measured_grip_bounds=tuple(measured_grip_bounds)
    axis5_observed_range=tuple(axis5_observed_range) if axis5_observed_range is not None else None
    def axis5_in_range(rows):
        return axis5_observed_range is None or axis5_observed_range[0]<=rows[5]['position']<=axis5_observed_range[1]
    def check():
        if stop.is_set():raise _Abort('stopped','operator stop')
        if deadline is not None and clock()>=deadline:raise _Abort('timeout','phase deadline')
    def callback(cb):
        check()
        if cb is None:return True
        try:value=cb()
        except Exception as e:raise _Abort('observation_unavailable',str(e))
        check();return value
    def emit(item):
        check()
        try:sink(item)
        except Exception as e:raise _Abort('observation_unavailable',str(e))
        check()
    def frames():
        data=callback(capture);now=clock();oldest=None
        names=('front','side') if observation_mode=='dual' else ('front',)
        if not isinstance(data,dict) or set(data)!=set(names):raise _Abort('observation_unavailable','required frames missing')
        for name in names:
            item=data[name]
            if not isinstance(item,dict):raise _Abort('observation_unavailable','invalid frame')
            jpeg,ts=item.get('jpeg'),item.get('read_interval_s')
            if (not isinstance(jpeg,bytes) or len(jpeg)<4 or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9') or
                not isinstance(ts,(list,tuple)) or len(ts)!=2 or
                any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) for x in ts) or
                not ts[0]<=ts[1]<=now or now-ts[0]>frame_max_age):
                raise _Abort('observation_unavailable','invalid or stale frame')
            reused=False
            if observation_mode=='onboard':
                sequence=item.get('sequence');prior=camera_last_sample.get(name)
                if type(sequence) is not int or sequence<0 or (prior is not None and sequence<=prior[2]):
                    raise _Abort('observation_unavailable','onboard frame sequence missing or repeated')
            if _open_only_332:
                digest=hashlib.sha256(jpeg).digest();prior=camera_last_sample.get(name)
                if prior is not None:
                    old_ts,old_digest=prior[:2]
                    if ts[1]<old_ts[1]:raise _Abort('observation_unavailable','camera timestamp regressed')
                    if ts[1]==old_ts[1]:
                        if tuple(ts)!=old_ts or digest!=old_digest:
                            raise _Abort('observation_unavailable','frame changed without new receive')
                        reused=True
            oldest=ts[0] if oldest is None else min(oldest,ts[0])
            emit(dict(kind='frame',camera=name,jpeg=jpeg,read_interval_s=tuple(ts),
                      exposure_freshness='unknown',receive_reused=reused))
            if clock()-oldest>frame_max_age:raise _Abort('observation_unavailable','frame recording delayed')
            if _open_only_332:camera_last_sample[name]=(tuple(ts),digest,item.get('sequence'))
        return oldest
    def raw(i):
        check();start=clock();end_time=start+.5
        try:row=sdk.read_axis(i,clock,end_time)
        except Exception as e:raise _Abort('communication_failed',str(e))
        end=clock();check()
        if end>end_time:raise _Abort('communication_failed','axis read timeout')
        if not isinstance(row,dict):raise _Abort('communication_failed','invalid axis data')
        return row,start,end
    def reads(record=True):
        rows={}
        for i in range(1,6):
            row,start,end=raw(i);rows[i]=row
            if record:emit(dict(kind='joint',axis=i,sample=dict(row),read_interval_s=(start,end)))
        return rows
    def sample():
        if callback(supervisor) is not True:raise _Abort('observation_unavailable','supervisor unavailable')
        oldest=frames();rows=reads()
        if clock()-oldest>frame_max_age:raise _Abort('observation_unavailable','feedback delayed past frame age')
        return rows
    def healthy(rows):
        try:return all(r['torque']==1 and r['fault']==0 and r['voltage']>55 and (r['drive']&1023)<max_drive for r in rows.values())
        except (KeyError,TypeError):return False
    def initial(rows):
        try:return (healthy(rows) and axis5_in_range(rows) and all(not r['moving'] for r in rows.values()) and
                    all(rows[i]['goal']==expected_axes[i]['goal'] and
                        abs(rows[i]['position']-expected_axes[i]['position'])<=(axis5_tolerance if i==5 else 1) for i in range(1,6)) and
                    measured_grip_bounds[0]<=rows[4]['position']<open_target<=measured_grip_bounds[1] and
                    open_target-rows[4]['position']<=max_open_step and 1<=rows[4]['speed']<=30)
        except (KeyError,TypeError):return False
    def inactive(rows,active,other_goal):
        try:
            return (healthy(rows) and axis5_in_range(rows) and all(not rows[i]['moving'] and rows[i]['goal']==baseline[i]['goal'] and
                    abs(rows[i]['position']-baseline[i]['position'])<=(axis5_tolerance if i==5 else 1) for i in (1,2,3,5)))
        except (KeyError,TypeError):return False
    def hold():
        nonlocal goal
        if not attempted:return 'not attempted'
        try:
            start=clock();r=sdk.read_axis(axis,clock,start+.5)
            if clock()>start+.5 or r['goal']!=goal or r['torque']!=1 or r['fault'] or (r['drive']&1023)>=max_drive:
                return 'unconfirmed'
            pos=r['position']
            if axis!=4 or not measured_grip_bounds[0]<=pos<=measured_grip_bounds[1]:return 'unconfirmed'
            start=clock();sdk.write_word(axis,42,pos,clock,start+.5)
            if clock()>start+.5:return 'unconfirmed'
            start=clock();feedback=sdk.read_axis(axis,clock,start+.5)
            if clock()<=start+.5 and feedback['goal']==pos and feedback['torque']==1:
                goal=pos
                return 'goal readback only; physical stop unverified'
        except Exception:
            try:sdk.recovery_required=True
            except Exception:pass
        return 'unconfirmed'
    def send(active,target,other_goal,expected_position,expected_goal):
        nonlocal axis,goal,attempted,deadline
        if active!=4 or target!=open_target:
            raise _Abort('precondition_failed','only gripper opening is supported')
        if callback(supervisor) is not True:raise _Abort('observation_unavailable','supervisor unavailable')
        oldest=frames();emit(dict(kind='command_intent',axis=active,address=42,value=target,time=clock()))
        if callback(supervisor) is not True:raise _Abort('observation_unavailable','supervisor unavailable')
        rows=reads(False)
        if (not inactive(rows,active,other_goal) or rows[active]['moving'] or
                rows[active]['goal']!=expected_goal or abs(rows[active]['position']-expected_position)>1):
            raise _Abort('feedback_mismatch','state changed before goal')
        last,start,end=raw(active)
        if (not healthy({active:last}) or last['moving'] or last['goal']!=rows[active]['goal'] or
                last['position']!=rows[active]['position'] or not 1<=last['speed']<=30):
            raise _Abort('feedback_mismatch','active axis changed before goal')
        if end-oldest>frame_max_age:raise _Abort('observation_unavailable','frame became stale')
        check();axis=active;goal=target;attempted=True;deadline=clock()+phase_timeout
        start=clock();limit=start+.5
        try:sdk.write_word(active,42,target,clock,limit)
        except Exception as e:raise _Abort('communication_failed',str(e))
        check()
        if clock()>limit:raise _Abort('communication_failed','write deadline exceeded')
        emit(dict(kind='command_returned',axis=active,address=42,value=target,time=clock()))
    try:
        check()
        if getattr(sdk,'recovery_required',True) or sdk.verify_codec().get('ok') is not True:
            return result('precondition_failed','SDK')
        check()
        for n in range(4):
            if n:sleep(.1);check()
            rows=sample()
            if not initial(rows):return result('precondition_failed','starting state differs')
            if baseline is None:baseline=rows
            if (not inactive(rows,4,None) or abs(rows[4]['position']-baseline[4]['position'])>1):
                return result('precondition_failed','starting state changed')
        stages=(('opening',4,open_target,None),)
        for phase,active,target,other in stages:
            send(active,target,other,rows[active]['position'],rows[active]['goal'])
            best=rows[active]['position'];last_progress=clock();stable=[];plateau=[]
            while True:
                rows=sample();r=rows[active];now=clock()
                if (not inactive(rows,active,other) or r['goal']!=target or
                    not measured_grip_bounds[0]<=r['position']<=measured_grip_bounds[1]):
                    raise _Abort('feedback_mismatch','state changed during movement')
                p=r['position']
                if (active==4 and p>best) or (active==2 and p<best):best=p;last_progress=now
                if (active==4 and p<best-2) or (active==2 and p>best+2):raise _Abort('feedback_mismatch','opposite movement')
                stable=(stable+[p])[-3:] if not r['moving'] and abs(p-target)<=2 else []
                plateau=(plateau+[p])[-4:] if not r['moving'] else []
                if len(stable)==3 and max(stable)-min(stable)<=1:
                    if _open_only_332:return result('target_observed','encoder within two ticks; physical opening unverified')
                    break
                if (_open_only_332 and now-last_progress>=1 and len(plateau)==4 and
                        max(plateau)-min(plateau)<=1):
                    held=hold()
                    if held!='goal readback only; physical stop unverified':
                        return result('hold_unconfirmed','plateau hold unconfirmed',held)
                    try:emit(dict(kind='hold_readback',axis=4,goal=goal,time=clock(),
                                  physical_stop_verified=False))
                    except _Abort as e:return result(e.status,e.detail,held)
                    return result('plateau_observed','actual plateau held; target and release unverified',held)
                if now-last_progress>=1:raise _Abort('stalled','no encoder progress')
                sleep(.05);check()
        phase='returned';return result('returned_for_visual_inspection','encoder only; release and stop unverified')
    except _Abort as e:
        if e.status=='communication_failed':
            held=hold() if attempted else 'not attempted'
            try:sdk.recovery_required=True
            except Exception:pass
            return result(e.status,e.detail,held)
        return result(e.status,e.detail,hold())
    except (Exception,KeyboardInterrupt) as e:
        held=hold() if attempted else 'not attempted'
        try:sdk.recovery_required=True
        except Exception:pass
        return result('communication_failed',str(e),held)
