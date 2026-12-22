"""Local decisions for an attended N01 load. No actuators are opened on import."""
from .onboard_command_cycle import OnboardCommandCycle
from .decide import decide


def search_decision(markers, height):
    by_id={m.id:m for m in markers}
    if len(by_id)!=len(markers):
        return 'ambiguous'
    if any(5<=i<=24 for i in by_id):
        return 'wrong_shelf'
    one,box=by_id.get(1),by_id.get(30)
    if one and box:
        x,y=one.center
        u,v=box.center
        if abs(x-u)<=one.side_px and v<y and one.hamming==box.hamming==0:
            return 'candidate'
        return 'ambiguous'
    # Once the row is low enough, tilt cannot find an off-screen left column.
    row=sorted((m for m in markers if 1<=m.id<=4),key=lambda m:m.id)
    if len(row)>=2 and min(m.center[1] for m in row)>.60*height:
        if any(l.center[0]>=r.center[0] for l,r in zip(row,row[1:])):
            return 'ambiguous'
        if not one and row[0].id==2 and row[0].center[0]<row[0].side_px*2:
            return 'left_out_of_view'
    if row and max(m.center[1]+m.side_px/2 for m in row)>.94*height:
        return 'target_not_seen'
    return 'raise'


def run_pick(task,layout,view,validate,run_stage,latest):
    """Require an observed, calibrated target and the team's independent lift check."""
    def blocked(reason):
        return dict(reason=reason,lifted=False)
    op,slot=decide(task,view,None,layout.n)
    if op!='pick':
        return blocked(slot if op=='fail' else 'not_pick')
    if (tuple(task)!=('load','N01',1,'milk') or slot.marker_id!=30 or
            layout.slot_marker.get(1)!=('N01',1) or not slot.center_mm):
        return blocked('wrong_target')
    cmd=dict(op='pick',shelf=task.shelf,slot=task.slot,slot_id=1,item=task.item,
             center_mm=slot.center_mm,yaw_deg=slot.yaw_deg)
    if not callable(validate):
        return blocked('calibration_required')
    first=latest()
    if not first or not validate(cmd,first):
        return blocked('unconfirmed_target')
    if not callable(run_stage):
        return blocked('shelf_stage_unavailable')
    cycle=OnboardCommandCycle(run_stage)
    ok,reason=cycle(cmd,dict(first,latest_frame=latest))
    return dict(reason=reason,lifted=bool(ok and cycle.state=='held'),last_stage=cycle.last_stage)
