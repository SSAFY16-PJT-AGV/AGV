"""Best-effort hold of an owned servo goal; no devices are opened here.

Goal readback is not proof of a physical stop. A blocking SDK call cannot be
interrupted by this helper and failed communication can leave a goal active.
"""
import time


def hold_current_position(sdk, axis, expected_goal, *, threshold=None,
                          direction=None, clock=time.monotonic, authorize=None):
    """Read current position and hold it independently of a motion threshold.

    A transient read failure is retried once. A write is never repeated after
    an uncertain result: readback is used to distinguish a possible success.
    Numeric thresholds are evaluated after hold, and never suppress the hold.
    """
    def out(status, *, position=None, goal=None, retained=None, error=None):
        return {'status':status,'position':position,'goal':goal,
                'threshold_retained':retained,'physical_stop_verified':False,'error':error}
    if (type(axis) is not int or not 1<=axis<=253 or type(expected_goal) is not int or
        not 0<=expected_goal<=1023 or not callable(clock) or
        ((threshold is None) != (direction is None)) or
        (threshold is not None and (type(threshold) is not int or not 0<=threshold<=1023 or
                                    direction not in ('at_least','at_most')))):
        return out('invalid_request')
    def read():
        start=clock();row=sdk.read_axis(axis,clock,start+.5)
        if clock()>start+.5 or not isinstance(row,dict): raise RuntimeError('invalid or delayed servo read')
        p,g=row.get('position'),row.get('goal')
        if type(p) is not int or not 0<=p<=1023 or type(g) is not int or not 0<=g<=1023:
            raise RuntimeError('invalid servo position or goal')
        return row
    last_error=None
    for _ in range(2):
        try:
            initial=read();break
        except Exception as exc:last_error=str(exc)
    else:return out('read_unavailable',error=last_error)
    if initial['goal']!=expected_goal:return out('ownership_mismatch',position=initial['position'],goal=initial['goal'])
    if initial.get('torque')!=1 or initial.get('fault')!=0:
        return out('axis_unavailable',position=initial['position'],goal=initial['goal'])
    target=initial['position'];write_error=None
    if authorize is not None and not authorize(initial):
        return out('hold_cancelled',position=target,goal=expected_goal)
    try:
        start=clock();sdk.write_word(axis,42,target,clock,start+.5)
        if clock()>start+.5:raise RuntimeError('hold write exceeded deadline')
    except Exception as exc:write_error=str(exc)
    try:after=read()
    except Exception as exc:return out('readback_unavailable',position=target,error=str(exc))
    if after['goal']!=target or after.get('torque')!=1 or after.get('fault')!=0:
        return out('hold_unconfirmed',position=after['position'],goal=after['goal'],error=write_error)
    retained=None
    if threshold is not None:
        retained=(after['position']>=threshold if direction=='at_least' else after['position']<=threshold)
    return out('goal_readback_after_write_error' if write_error else 'goal_readback',
               position=after['position'],goal=target,retained=retained,error=write_error)
