# -*- coding: utf-8 -*-
"""관측(ShelfView)과 들고 있는 것으로 할 일을 정한다. 하드웨어·메시지와 상관없는 순수 함수."""
from .model import ShelfView, SlotView


class _Conflict(SlotView):
    """A contradictory reading stays unknown through all pans of this observation."""
    __slots__ = ()


def _unknown(k, center=None, conflict=False):
    cls = _Conflict if conflict else SlotView
    return cls(k, "unknown", None, center, None)


def _unseen(view, wrong=None):
    return ShelfView(view.shelf, False, {k: _unknown(k) for k in view.slots}, None, wrong)


def _read_slot(view, k):
    """Do not let a misnumbered observation, or a product marker, confirm vacancy."""
    slot = view.slots.get(k)
    if not view.seen or slot is None:
        return _unknown(k)
    if (type(slot.slot) is not int or slot.slot != k or
            (not slot.has_item and slot.marker_id is not None)):
        return _unknown(k, conflict=True)
    return slot


def view_from_perception(res, shelf, layout):
    """perceive_shelf() 결과 dict -> ShelfView."""
    sh = res.get("shelf") or {}
    seen = sh.get("ok") is True and sh.get("shelf_id") == shelf
    wrong = None
    if not seen:
        others = set()
        for m in res.get("markers") or []:
            if m.get("kind") == "slot" and m.get("id") in layout.slot_marker:
                sid = layout.slot_marker[m["id"]][0]
                if sid != shelf:
                    others.add(sid)
        if isinstance(sh.get("shelf_id"), str) and sh["shelf_id"] and sh["shelf_id"] != shelf:
            others.add(sh["shelf_id"])
        wrong = sorted(others)[0] if others else None
    ids = layout.shelves.get(shelf, ())
    count = len(ids) or layout.n
    slots = {}
    for s in res.get("slots") or []:
        k = s.get("slot") if isinstance(s, dict) else None
        if type(k) is not int or not 1 <= k <= count or not seen:
            continue
        state, marker = s.get("state"), s.get("marker_id")
        if (k in slots or s.get("ambiguous", False) is not False or s.get("shelf", shelf) != shelf or
                ("slot_id" in s and (type(s["slot_id"]) is not int or not ids or s["slot_id"] != ids[k - 1])) or
                not isinstance(state, str) or not state or
                (state in ("empty", "unknown") and marker is not None)):
            slots[k] = _unknown(k, s.get("center_mm"), conflict=True)
        else:
            slots[k] = SlotView(k, state, marker, s.get("center_mm"), s.get("yaw_deg"))
    for k in range(1, count + 1):
        slots.setdefault(k, _unknown(k))
    pose = None
    if seen:
        pose = {"x_mm": sh["x_mm"], "y_mm": sh["y_mm"], "z_mm": sh.get("z_mm"), "yaw_deg": sh["yaw_deg"]}
    return ShelfView(shelf, seen, slots, pose, wrong)


def merge_views(views, min_empty_frames=1):
    """같은 선반을 본 프레임들을 합친다. 빈칸은 요구한 수만큼 모두 확인해야 한다."""
    if not views:
        return None
    shelf = views[0].shelf
    for v in views:
        if v.shelf != shelf or v.wrong_shelf:
            return _unseen(views[0], v.wrong_shelf or v.shelf)
    good = [v for v in views if v.seen]
    if not good:
        return _unseen(views[0])
    slots = {}
    for k in sorted(good[0].slots):
        samples = [_read_slot(v, k) for v in good]
        obs = [s for s in samples if s.state != "unknown"]
        states = set(s.state for s in obs)
        conflict = len(states) > 1 or any(isinstance(s, _Conflict) for s in samples)
        incomplete = "empty" in states and (not views[-1].seen or len(obs) < min_empty_frames
                                            or len(obs) != len(good))
        if conflict or incomplete or len(obs) * 2 < len(good):
            # Even one detected object precludes declaring the slot vacant on a later pan.
            slots[k] = _unknown(k, _mean([s.center_mm for s in samples]),
                                conflict=conflict or any(s.has_item for s in obs))
            continue
        c = _mean([s.center_mm for s in obs])
        yaws = [s.yaw_deg for s in obs if s.yaw_deg is not None]
        slots[k] = SlotView(k, obs[0].state, obs[0].marker_id, c, sum(yaws) / len(yaws) if yaws else None)
    poses = [v.pose for v in good]
    pose = dict((key, sum(p[key] for p in poses) / len(poses)) for key in ("x_mm", "y_mm", "yaw_deg"))
    pose["z_mm"] = poses[0].get("z_mm")
    return ShelfView(shelf, True, slots, pose, None)


def combine_views(a, b):
    """서로 다른 방향의 관측을 합친다. 이전의 빈칸 판정은 새 시점에서도 확인해야 한다."""
    if a is None:
        return b
    if b is None:
        return a
    if a.shelf != b.shelf or a.wrong_shelf or b.wrong_shelf:
        return _unseen(a, a.wrong_shelf or b.wrong_shelf or b.shelf)
    if not a.seen:
        return b
    slots = {}
    for k in sorted(a.slots):
        x, y = _read_slot(a, k), _read_slot(b, k)
        if isinstance(x, _Conflict) or isinstance(y, _Conflict):
            slots[k] = x if isinstance(x, _Conflict) else y
        elif y.state == "unknown":
            slots[k] = _unknown(k, x.center_mm) if x.state == "empty" else x
        elif x.state == "unknown" or x.state == y.state:
            slots[k] = y
        else:
            slots[k] = _unknown(k, x.center_mm, conflict=True)
    return ShelfView(a.shelf, True, slots, a.pose, None)


def pan_toward(view, slots, s1_axis_x_mm, pan_range):
    """보이지 않은 칸들(slots) 가운데를 보게 하는 1번 각도(도, 왼쪽 +). 못 정하면 None."""
    pts = [view.slots[k].center_mm for k in slots if view.slots[k].center_mm is not None]
    if not view.seen or not pts:
        return None
    import math
    x = sum(p[0] for p in pts) / len(pts) - s1_axis_x_mm
    y = sum(p[1] for p in pts) / len(pts)
    a = math.degrees(math.atan2(y, x))
    return max(pan_range[0], min(pan_range[1], round(a, 1)))


def good_slots(views, k):
    return [v.slots[k] for v in views if k in v.slots and v.slots[k].center_mm is not None]


def _mean(pts):
    pts = [p for p in pts if p is not None]
    if not pts:
        return None
    n = float(len(pts))
    return [round(sum(p[i] for p in pts) / n, 1) for i in range(len(pts[0]))]


def decide(task, view, carrying, n_slots):
    """반환: ("pick", SlotView) | ("place", SlotView) | ("observe", None) | ("fail", 이유)."""
    if view.shelf != task.shelf or view.wrong_shelf:
        return ("fail", "wrong_shelf")
    if task.action == "observe":
        if not view.seen:
            return ("fail", "shelf_not_seen")
        return ("observe", None)
    if type(task.slot) is not int or not (1 <= task.slot <= n_slots):
        return ("fail", "bad_task")
    if task.action == "load" and carrying is not None:
        return ("fail", "already_carrying")
    if task.action == "unload" and (carrying is None or (task.item is not None and carrying != task.item)):
        return ("fail", "not_carrying")
    if not view.seen:
        return ("fail", "shelf_not_seen")
    s = _read_slot(view, task.slot)
    if s.state == "unknown":
        return ("fail", "slot_unknown")
    if task.action == "load":
        if s.state == "empty":
            return ("fail", "slot_empty")
        if task.item is not None and s.state != task.item:
            return ("fail", "wrong_item")
        return ("pick", s)
    if s.state != "empty":
        return ("fail", "slot_occupied")
    if s.center_mm is None:
        return ("fail", "slot_unknown")
    return ("place", s)


def verify(task, after, item):
    """동작 뒤 다시 본 결과로 확인. 반환: None(맞음) 또는 이유."""
    if (not after.seen or after.shelf != task.shelf or after.wrong_shelf or
            type(task.slot) is not int or task.slot < 1):
        return "verify_failed"
    st = _read_slot(after, task.slot).state
    if task.action == "load":
        return None if st == "empty" else "verify_failed"
    return None if st == item else "verify_failed"
