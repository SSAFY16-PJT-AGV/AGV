"""Physical-1 saved drive view. No motors, no shelf scan, no port on import."""
import time
from agv import arm
from .field_owner import upward_progress, validate_rows
from .servo_hold import hold_current_position


def restore_drive_view(bus, live, read, saved, initial_goal, fixed, report, publish,
                       *, camera_only=False):
    """Read the team's saved pose. Automatic full-arm motion stays disabled.

    Track the saved destination in bounded increments at the verified speed.
    Keep each waypoint as the servo goal until the next one. Replacing every
    waypoint with the encoder reading unloads the linkage and causes rebound.
    """
    pose=arm.saved_pose({'arm':{'servo_angles':saved}})
    if (not pose or arm._backend is not None or len(fixed)!=4 or
            any(abs(a-b)>1 for a,b in zip(fixed,[538,749,172,466])) or
            [round(arm.RAW_CENTER+float(pose[str(i)])*arm.RAW_PER_DEG) for i in (1,2,3,5)]!=[538,748,171,523]):
        raise RuntimeError('unrecognized drive pose or busy arm')
    if camera_only and initial_goal not in (683,684):
        raise RuntimeError('camera-only hold not verified')
    if not camera_only and not 727<=initial_goal<=729:
        raise RuntimeError('expected verified D07 recovery hold')
    target=round(arm.RAW_CENTER+pose['5']*arm.RAW_PER_DEG)
    sdk,_,exclusive=bus
    end=time.monotonic()+68.
    def check():
        if not live() or time.monotonic()>=end or not exclusive() or sdk.recovery_required:
            raise RuntimeError('drive pose permit lost')

    def snapshot(goal):
        check()
        deadline=time.monotonic()+.5
        rows={i:sdk.read_axis(i,time.monotonic,deadline) for i in range(1,6)}
        check()
        if time.monotonic()>deadline:
            raise RuntimeError('drive pose feedback expired')
        for i,x in enumerate(fixed,1):
            r=rows[i]
            if (r['goal']!=x or abs(r['position']-x)>2 or r['moving'] or r['fault']
                    or r['voltage']<=55 or r['torque']!=1 or (r['drive'] & 1023)>=300):
                raise RuntimeError('fixed arm axis changed')
        r=rows[5]
        if (r['goal']!=goal or r['speed']!=75 or r['torque']!=1 or r['fault']
                or r['voltage']<=55 or not 523<=r['position']<=750 or (r['drive'] & 1023)>=300):
            raise RuntimeError('invalid camera feedback')
        return rows

    def frame():
        check()
        stamp=time.monotonic()
        f=read()
        check()
        if f is None or time.monotonic()-stamp>.4:
            raise RuntimeError('camera observation unavailable')
        return f

    def hold(goal):
        if not exclusive() or sdk.recovery_required:
            raise RuntimeError('camera hold unavailable')
        result=hold_current_position(sdk,5,goal,authorize=lambda r:
            exclusive() and not sdk.recovery_required and 523<=r['position']<=750
            and r['voltage']>55 and r['speed']==75)
        report['home_hold']=result
        if result['status']!='goal_readback':
            raise RuntimeError('unconfirmed camera hold')
        return result['goal']

    def unloaded(goal,start):
        count=0
        previous=None
        for _ in range(12):
            rows=snapshot(goal)
            validate_rows(rows,require_torque=True)
            r=rows[5]
            p=r['position']
            if (r['drive'] & 1023)>30 or not 4<=start-p<=13:
                raise RuntimeError('partial camera step did not settle')
            count=count+1 if r['drive']==0 and previous==p else int(r['drive']==0)
            if count>=4:
                return p
            previous=p
            time.sleep(.06)
        raise RuntimeError('camera failed to unload')

    owned=initial_goal
    pending=None
    try:
        rows=snapshot(owned)
        validate_rows(rows,require_torque=True)
        if (rows[5]['drive'] & 1023)>30:
            raise RuntimeError('initial camera load')
        before=frame()
        prev=rows[5]['position']
        publish(prev)
        for _ in range(50):
            if prev<=529:
                break
            # Plan from the fresh read immediately preceding the write.
            r=snapshot(owned)[5]
            start=r['position']
            if (r['moving'] or abs(start-prev)>1 or abs(start-owned)>5 or
                    (r['drive'] & 1023)>90):
                raise RuntimeError('unstable camera waypoint')
            goal=max(target,start-12)
            if not 7<=start-goal<=13 or goal>=owned:
                raise RuntimeError('invalid remaining camera travel')
            event=dict(start=start,goal=goal)
            report['tilt'].append(event)
            check()
            pending=goal
            deadline=time.monotonic()+.5
            sdk.write_word(5,42,goal,time.monotonic,deadline)
            if time.monotonic()>deadline:
                raise RuntimeError('camera write overdue')
            owned=goal
            until=time.monotonic()+1.
            last=None
            partial=None
            while time.monotonic()<until:
                frame()
                s=snapshot(goal)[5]
                p=s['position']
                event.update(actual=p,load=s['drive'] & 1023)
                if camera_only:
                    event.setdefault('samples',[]).append([p,event['load'],s['moving']])
                if not goal-1<=p<=start+1:
                    raise RuntimeError('unexpected camera motion')
                # A measured six-tick descent may leave the linkage under
                # tension. Stop at actual and verify release before continuing.
                # Never send another downward target while this load persists.
                if (camera_only and not s['moving'] and p-goal==6 and
                        6<=start-p<=13 and (s['drive'] & 1023)<=105):
                    if partial==p:
                        pending=None
                        owned=hold(goal)
                        event['partial_hold']=owned
                        if abs(owned-p)>1:
                            raise RuntimeError('partial hold shifted')
                        p=unloaded(owned,start)
                        event['unloaded']=p
                        break
                    partial=p
                else:
                    partial=None
                if (not s['moving'] and abs(p-goal)<=5 and (s['drive'] & 1023)<=90
                        and 4<=start-p<=13):
                    if last is not None and abs(p-last)<=1:
                        break
                    last=p
                else:
                    last=None
                time.sleep(.04)
            else:
                raise RuntimeError('camera waypoint stalled')
            after=frame()
            dy=upward_progress(after,before)
            event['dy']=-dy if dy is not None else None
            if dy is None:
                raise RuntimeError('downward view change unconfirmed')
            publish(p)
            before,prev=after,p
        else:
            raise RuntimeError('drive pose step limit')
    finally:
        if pending is not None:
            # Also stop at the measured position on loss of the server permit.
            # Never write after another owner took the bus or retry a hold.
            owned=hold(pending)

    time.sleep(1.5)
    for _ in range(3):
        rows=snapshot(owned)
        validate_rows(rows,require_torque=True)
        r=rows[5]
        got={'5':arm.raw_to_deg(r['position'])}
        diff=arm.pose_diff(pose,got)
        report['drive_pose']=dict(saved=pose['5'],measured=got['5'],diff=diff)
        if (not 523<=r['position']<=529 or (r['drive'] & 1023)>30 or
                diff is None or diff>arm.POSE_TOL_DEG):
            raise RuntimeError('camera outside drive view')
        publish(r['position'])
        time.sleep(.06)
