# -*- coding: utf-8 -*-
"""서버 주문으로 움직이기: MQTT 연결(MqttLink)과 주행(ExploreRunner + Navigator)을 잇는다.

주행 루프에서 프레임마다 step()을 부른다. 하는 일:
  1. 받은 주문 처리: 새 작업이면 Navigator.set_route(nodes, released_until) 후 재개, 같은 작업의 다음
     주문이면 Navigator.extend(released_until)(대기 중이었으면 재개). 안 되면 거절하고 상태 메시지의
     rejected에 이유를 싣는다(서버가 이벤트 토픽에 다른 종류를 받으면 오류로 봐서 이벤트로는 안 보냄).
  2. 해제 노드에 서면 rear_clear 이벤트를 한 번 보낸다(서버 브랜치 제안 형식). 마지막 노드면 작업 끝.
  3. 상태를 state_hz로(바뀌면 바로) 보낸다: 마지막 노드, 엣지, 진행률, 자세(mm, 도), 상태, 배터리.
  3-1. 마지막 노드에 섰고 주문에 선반 작업(action_at_end: load 집기 | unload 놓기 | observe 보기)이 있으면
     tasks(agv.task.TaskExecutor)로 그 작업을 한다. 하는 동안 상태는 WORKING이고, 끝나면 선반 관측
     (작업 전·후)과 작업 결과를 보낸 뒤 작업을 끝낸다. 메시지 형식은 task_msgs.py 한 곳에 있다.
     실물 차량에서 실행기가 없는 선반 작업은 경로를 시작하기 전에 거부한다.
  4. 브로커 연결이 link_loss_s 넘게 끊기면 그 자리에 선다(설계 7.3절 5번). 다시 붙어도 저절로 가지
     않는다(resume_after_reconnect를 켜면 남은 해제 구간을 이어 감) - 재동기화 규약이 정해지면 바꾼다.

처음에는 서 있다(state IDLE, last_node = 놓인 노드). 로봇은 시작 노드 조금 앞(라인 위)에 놓고,
첫 주문의 첫 노드는 그 시작 노드여야 한다. 그다음 새 작업은 이전 작업의 마지막 노드에서 시작해야 한다.

상태 값: IDLE(주문 없음·작업 끝) | MOVING | WAITING(해제 노드에서 다음 해제를 기다림) | WORKING(선반 작업 중)
| ERROR(error에 이유).
표준 라이브러리만 쓴다. Python 3.6 호환.
"""
import copy
import json
import math
import time
import uuid

from .geometry import MapGeometry
from .observations import RouteObservations
from .orders import OrderBook, OrderRejected
from .segments import SegmentRules
from .task_msgs import TaskRejected, decode_action, encode_result, encode_shelf, state_fields
from ..task.prepare_pick import Preparation, validate_preparation

NAV_ERRORS = ("nav_off_route", "nav_spur_missed", "nav_gave_up", "line_lost")


def map_ref_of(navmap):
    return "%s@v%s" % (navmap.map_id, navmap.version if navmap.version is not None else 0)


class LinkController(object):
    def __init__(self, link, nav, raw_map, start_node=None, waiting="zones", state_hz=5.0,
                 link_loss_s=1.0, resume_after_reconnect=False, battery=None, log=None, clock=time.time,
                 tasks=None, slot_driver=None):
        if tasks is not None and slot_driver is not None:
            raise ValueError("only one arm owner is allowed")
        self.slot_driver = slot_driver
        self.preparation = None
        self._parking_target = None
        self.link = link
        self.nav = nav
        self.book = OrderBook(map_ref_of(nav.m))
        self.geom = MapGeometry(raw_map)
        self.rules = SegmentRules(raw_map, waiting)
        self.start_node = start_node
        self.state_period = 1.0 / float(state_hz) if state_hz else 0.2
        self.link_loss_s = float(link_loss_s)
        self.resume_after_reconnect = resume_after_reconnect
        self.battery = battery
        self._log = log
        self.clock = clock
        self.session = uuid.uuid4().hex[:16]
        self.runner = None
        self.error = None
        self.rejected = None
        self._event_n = 0
        self._obs_n = 0
        self._stopped = set()           # rear_clear를 보낸 (order_id, seq)
        self._last_pub = None
        self._last_status = None
        self.n_orders = 0
        self._anchor = None             # (노드, 경로 순번, odo): 마지막으로 선 해제 노드
        self.tasks = tasks              # 선반 작업 실행기(agv.task.TaskExecutor). 없으면 끝 동작 무시
        self._order_task = {}           # order_id -> Task(끝 동작)
        self._task = None               # 진행 중인 선반 작업 {"order": 주문, "task": Task}
        self._msg_n = 0
        get_generation = getattr(link, "disconnect_generation", None)
        self._seen_disconnect_generation = get_generation() if get_generation is not None else None
        self._strict_disconnect_latched = False
        self._reconcile_event = None
        self._reconcile = None
        if getattr(link, 'reconcile_key', None) is not None:
            from .reconcile import ReconcileRobot
            self._reconcile = ReconcileRobot(link.robot_id, link.reconcile_key)
        self._route_hold = False
        self._observe_route = (self.tasks is None and self._reconcile is None
                               and callable(getattr(self.link, "publish_observation", None)))
        if self._observe_route and callable(getattr(link, "enable_route_hold", None)):
            link.enable_route_hold()

    def _holds_for(self, release):
        """해제 노드에 섰나. 합류점이 패치에 겹친 자리(J03·J07)는 그 패치에 선 것도 해제 노드로 본다
        (Navigator.holds_for). holds_for가 없는 nav(테스트용 가짜)는 at_node만 본다."""
        f = getattr(self.nav, "holds_for", None)
        return f(release) if f is not None else self.nav.at_node == release

    # ---------- 연결 ----------
    def attach(self, runner):
        """runner를 만든 직후 부른다. 첫 주문까지 서 있게 한다."""
        self.runner = runner
        runner.hold("wait_order")
        self._note("link_wait_order", start=self.start_node, map=self.book.map_ref, session=self.session)

    def _note(self, msg, **kw):
        if self._log is not None:
            self._log(msg, **kw)

    def _consume_disconnect(self):
        get_generation = getattr(self.link, "disconnect_generation", None)
        if get_generation is None:
            return
        current = get_generation()
        previous = self._seen_disconnect_generation
        self._seen_disconnect_generation = current
        pending = getattr(self.link, "disconnect_pending", lambda: False)()
        if not pending and (previous is None or previous == current):
            return
        self._strict_disconnect_latched = True
        if self.error is None or (self._route_hold and self.error == "nav_off_route"):
            self.error = "link_lost"
            self._note("link_lost", state=None if self.runner is None else self.runner.state)
        runner = self.runner
        if runner is not None and runner.state != "hold" and runner.hold("link_lost"):
            self._note("link_lost_hold")

    def _consume_route_hold(self):
        # Called under the same connection lock as orders and stop events.
        poll = getattr(self.link, "poll_route_holds", None)
        if not self._observe_route or poll is None or self._route_hold:
            return
        requests = poll()
        order = self.book.current
        if (not requests or self.error or self._strict_disconnect_latched or not self.link.connected
                or not order or self.book.finished or order["action_at_end"]["type"] not in ("none", "prepare_pick")
                or getattr(self.runner, "route_observations", None) is None):
            return
        expected = dict(robot_session=self.session, map_id=self.book.map_ref,
                        order_id=order["order_id"], seq=order["seq"])
        if expected in requests:
            self._route_hold = True
            self._note("link_hold_requested", order_id=order["order_id"], seq=order["seq"])

    def _handle_fenced(self, payload):
        # Called while MqttLink holds its re-entrant connection lock.
        self._consume_disconnect()
        self._consume_route_hold()
        self._handle(payload)

    def _watch_stop_fenced(self):
        self._consume_disconnect()
        self._consume_route_hold()
        self._watch_stop()

    def _publish_observations(self):
        observations = getattr(self.runner, "route_observations", None)
        if observations is None:
            return
        order = self.book.current
        for fields in observations.drain():
            if order is None or self.book.finished:
                continue
            self._obs_n += 1
            msg = dict(fields, robot_session=self.session, map_id=self.book.map_ref,
                       order_id=order["order_id"], seq=order["seq"], obs_id=self._obs_n)
            try:
                queued = (self.link.connected and not self._strict_disconnect_latched
                          and self.link.publish_observation(msg))
            except Exception as exc:
                self._note("link_obs_failed", observation=msg, reason=type(exc).__name__)
            else:
                self._note("link_obs" if queued else "link_obs_failed", observation=msg)

    # ---------- 한 스텝 ----------
    def step(self, now=None, frame=None):
        """frame: 지금 카메라 프레임(선반 작업이 칸을 볼 때 씀)."""
        now = self.clock() if now is None else now
        self._now = now
        for msg, kw in getattr(self.link, "pop_notes", lambda: [])():
            self._note(msg, **kw)
        self._consume_disconnect()
        self._watch_link(now)
        # The frame preceded any order extension now waiting in the MQTT queue.
        self._publish_observations()
        poll_reconcile = getattr(self.link, 'poll_reconcile', None)
        process_reconcile = getattr(self.link, 'process_reconcile', None)
        if self._reconcile is not None and poll_reconcile is not None and process_reconcile is not None:
            for generation, signal, kind, payload in poll_reconcile():
                process_reconcile(generation, signal, kind, payload, self._handle_reconcile)
        poll_tagged = getattr(self.link, "poll_with_generation", None)
        process = getattr(self.link, "process_if_current", None)
        if poll_tagged is not None and process is not None:
            for generation, payload in poll_tagged():
                if not process(generation, payload, self._handle_fenced):
                    self._note("link_stale_order_discarded")
        else:
            for payload in self.link.poll():
                self._handle_fenced(payload)
        self._consume_disconnect()
        self._watch_link(now)
        fence = getattr(self.link, "run_with_disconnect_fence", None)
        if fence is None:
            self._watch_stop_fenced()
        else:
            fence(self._watch_stop_fenced)
        self._step_task(now, frame)
        if self.preparation is not None and not self.book.finished:
            self.preparation.step()
            if self.preparation.phase == "drive_ready":
                self.book.mark_finished()
            elif self.preparation.phase == "pose_failed":
                self.error = self.error or "pose_unconfirmed"
        st = self.state(now)
        if self._route_hold and self.runner.state == "hold" and not self.error and not self.runner.finished:
            # motors.set() preceded this request. Await the next frame's zero command.
            return st
        if (self._last_pub is None or now - self._last_pub >= self.state_period - 1e-6
                or st["status"] != self._last_status):
            self.link.publish_state(st)
            self._last_pub = now
            self._last_status = st["status"]
        return st

    def here(self):
        """로봇이 서 있는 노드(주문의 첫 노드와 맞춰 봄). 모르면 None."""
        r = self.runner
        if r is None or r.state != "hold":
            return None
        if self.nav.at_node is not None:
            return self.nav.at_node
        if r.hold_reason == "wait_order" and self.book.current is None:
            return self.start_node
        return None

    def _reconcile_snapshot(self):
        r, o = self.runner, self.book.current
        if (r is None or r.finished or r.state != 'hold' or r.hold_reason != 'nav_hold'
                or o is None or not self._holds_for(o['released_until'])
                or o.get('action_at_end') != {'type': 'none'}
                or self.error not in (None, 'link_lost', 'event_unconfirmed')
                or self.rejected is not None or self._reconcile_event is None
                or not (self._strict_disconnect_latched
                        or getattr(self.link, 'disconnect_pending', lambda: False)()
                        or self.error == 'event_unconfirmed')):
            return None
        if getattr(self.nav, '_strict_repeat', False):
            index = self.book.release_i
            route = self.nav.route
            if (type(index) is not int or not isinstance(route, list) or route != o['nodes']
                    or not 0 <= index < len(route) or route[index] != o['released_until']
                    or type(self.nav._target_i) is not int or self.nav._target_i != index
                    or type(self.nav._route_pos) is not int or self.nav._route_pos != index
                    or self.nav.target != o['released_until']):
                return None
        return {'robot_session': self.session, 'map_id': self.book.map_ref,
                'order_id': o['order_id'], 'seq': o['seq'], 'order_digest': self.book.current_digest,
                'release_index': self.book.release_i, 'stopped_at': self.nav.at_node,
                'event': copy.deepcopy(self._reconcile_event), 'safe_hold': True,
                'error_reason': self.error, 'book_finished': self.book.finished,
                'disconnect_pending': getattr(self.link, 'disconnect_pending', lambda: False)()}

    def _handle_reconcile(self, kind, payload, generation):
        from .reconcile import decode_message
        try:
            request = decode_message(payload)
            snapshot = self._reconcile_snapshot()
            if kind == 'request':
                return self._reconcile.probe(request, snapshot, generation)
            if kind == 'commit':
                return self._reconcile.commit(request, snapshot, generation)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return None
        return None

    def _reject(self, payload_order, reason):
        oid = seq = None
        if isinstance(payload_order, dict):
            oid, seq = payload_order.get("order_id"), payload_order.get("seq")
        self.rejected = {"order_id": oid, "seq": seq, "reason": reason}
        self._note("link_order_rejected", order_id=oid, seq=seq, reason=reason)

    def _handle(self, payload):
        if self.error == "line_lost" or getattr(self.runner, "hold_reason", None) == "line_lost":
            self._note("link_order_ignored", reason="line_lost")
            return
        if self._route_hold:
            self._note("link_order_ignored", reason="nav_off_route")
            return
        r = self.runner
        try:
            d = self.book.check(payload)
        except OrderRejected as e:
            order = None
            try:
                order = json.loads(payload.decode("utf-8") if isinstance(payload, bytes) else payload)
            except Exception:
                pass
            self._reject(order, e.args[0])
            return
        o = d.order
        if d.kind == "duplicate":
            self._note("link_order_duplicate", order_id=o["order_id"], seq=o["seq"])
            return
        if getattr(self.link, "disconnect_pending", lambda: False)():
            self._strict_disconnect_latched = True
            self.error = "link_lost"
            self._reject(o, "order requires explicit recovery after disconnect")
            return
        # A previously queued first order must not start after link loss.
        # Reconnect races are additionally fenced by MqttLink's queue lock.
        if not self.link.connected:
            self._reject(o, "order requires a connected link")
            return
        if r is None or r.finished:
            self._reject(o, "robot stopped (%s)" % (r.finish_reason if r is not None else "not ready"))
            return
        if self.error is not None:
            self._reject(o, "robot in error: %s" % self.error)
            return
        if self._task is not None:
            self._reject(o, "robot is busy with a shelf task")
            return
        task = None
        if o["action_at_end"]["type"] == "prepare_pick":
            try:
                if (not self._observe_route or not getattr(self.link, "hold_ready", False)
                        or self._strict_disconnect_latched):
                    raise ValueError("preparation requires live stop supervision")
                validate_preparation(o, self.nav.m, self.session, self.slot_driver)
            except ValueError as e:
                self._reject(o, str(e))
                return
        elif d.kind == "new":
            action = o["action_at_end"]
            physical = str(getattr(self.link, "robot_id", "")).startswith("physical-")
            if (physical or self.slot_driver is not None) and action != {"type": "none"}:
                if self.tasks is None or action.get("type") not in ("pick", "place", "load", "unload", "observe"):
                    self._reject(o, "unsupported physical task or missing executor")
                    return
            try:
                task = decode_action(o["action_at_end"], o["nodes"], self.nav.m,
                                     slot_of=getattr(self.tasks, "slot_of", None))
            except TaskRejected as e:
                self._reject(o, e.args[0])
                return
            if task is not None and self.tasks is None:
                self._note("link_action_ignored", order_id=o["order_id"], action=task.action)
                task = None
        try:
            if d.kind == "new":
                here = self.here()
                if here is None or here != o["nodes"][0]:
                    raise OrderRejected("robot is at %s, order starts at %s" % (here, o["nodes"][0]))
                if self.slot_driver is not None:
                    try:
                        if self.slot_driver.check_start() is not True:
                            raise RuntimeError("servo controller unavailable")
                    except Exception as exc:
                        self.error = "pose_start_unconfirmed"
                        self._note("link_pose_start_failed", reason=str(exc))
                        self._reject(o, self.error)
                        return
                self.nav.hold_at_end = True       # 마지막 노드에 닿아도 끝내지 않고 다음 작업을 기다림
                self.nav.set_route(o["nodes"], o["released_until"])
            else:
                if getattr(self.nav, "_strict_repeat", False):
                    previous = self.book.current
                    key = (previous["order_id"], previous["seq"])
                    if (not self.link.connected or r.state != "hold" or r.hold_reason != "nav_hold"
                            or not self._holds_for(previous["released_until"])
                            or key not in self._stopped):
                        raise OrderRejected("repeated route requires stop before extend")
                self.nav.extend(o["released_until"])
        except (OrderRejected, ValueError) as e:
            self._reject(o, e.args[0] if e.args else str(e))
            return
        strict = getattr(self.nav, "_strict_repeat", False)
        pending = getattr(self.link, "disconnect_pending", lambda: False)
        def cancel(reason):
            self.error = reason
            if reason == "link_lost":
                self._strict_disconnect_latched = True
            cancel_start = getattr(r, "cancel_unstarted_motion", None)
            if cancel_start is not None:
                cancel_start(reason)
            else:
                r.hold(reason)
            self._reject(o, "route start is uncertain")
        if not self.link.connected or pending():
            cancel("link_lost")
            return
        if strict:
            if r.state != "hold" or r.hold_reason not in ("wait_order", "nav_hold"):
                cancel("order_unconfirmed")
                return
            snapshot = copy.deepcopy(self.book.__dict__)
            try:
                arm = getattr(r, "arm_unstarted_disconnect_guard", None)
                if arm is not None:
                    arm(pending)
                if r.resume() is False or r.state == "hold":
                    raise RuntimeError("runner could not resume")
                if pending():
                    self.book.__dict__.clear(); self.book.__dict__.update(snapshot)
                    cancel("link_lost")
                    return
                self.book.commit(d)
                if (self.book.current != o or self.book.current_digest != d.digest
                        or self.book.seen.get((o["order_id"], o["seq"])) != d.digest):
                    raise RuntimeError("order commit did not match decision")
                if pending():
                    self.book.__dict__.clear(); self.book.__dict__.update(snapshot)
                    cancel("link_lost")
                    return
            except Exception:
                self.book.__dict__.clear(); self.book.__dict__.update(snapshot)
                cancel("link_lost" if pending() else "order_unconfirmed")
                return
        else:
            self.book.commit(d)
        if d.kind == "new":
            self.preparation = None
            self._parking_target = None
            # 이전 작업에서 선 노드의 순번은 새 경로에서 의미가 없다. 새 경로의 첫 노드에 서 있다.
            self._anchor = (o["nodes"][0], 0, r.odo)
            self._order_task = {o["order_id"]: task} if task is not None else {}
            if self._observe_route:
                r.route_observations = (RouteObservations()
                                        if o["action_at_end"]["type"] in ("none", "prepare_pick") else None)
        self.n_orders += 1
        if self._reconcile is not None:
            self._reconcile_event = None
        self.rejected = None
        self._note("link_order", kind=d.kind, order_id=o["order_id"], seq=o["seq"],
                   release=o["released_until"], nodes=o["nodes"])
        if not strict:
            if not self.link.connected or pending():
                cancel("link_lost")
                return
            if r.state == "hold" and r.hold_reason in ("wait_order", "nav_hold"):
                arm = getattr(r, "arm_unstarted_disconnect_guard", None)
                if arm is not None:
                    arm(pending)
                r.resume()
            else:
                r.policy_changed()

    # ---------- 정지·끊김 ----------
    def _watch_stop(self):
        r, b = self.runner, self.book
        if r is None or b.current is None:
            return
        if self._route_hold:
            # A pivot cannot stop here. Retry until the runner accepts the hold.
            if self.error is None and not r.finished:
                if r.state != "hold":
                    r.hold("nav_off_route")
                elif getattr(r, "_sent", None) == (0.0, 0.0):
                    self.error = "nav_off_route"
                    self._note("link_hold_zero_output")
            return  # no rear_clear or task completion for a server hold
        if ((getattr(self.nav, "_strict_repeat", False) or self._reconcile is not None)
                and self.error is not None
                and not (self._reconcile is not None and self.error == 'link_lost'
                         and self._reconcile_event is None)):
            return
        o = b.current
        key = (o["order_id"], o["seq"])
        release = o["released_until"]
        if r.state == "hold" and r.hold_reason in NAV_ERRORS:
            if self.error is None:
                self.error = r.hold_reason
                self._note("link_error", reason=self.error)
            return
        preparing = o["action_at_end"]["type"] == "prepare_pick"
        if preparing and b.at_final_release and r.state == "park":
            # The runner clears its target on BOTH arrival and parking timeout.
            # Remember the commanded distance while it is still observable.
            park = getattr(r, "_park", None) or {}
            self._parking_target = (park.get("target") if
                                    (park.get("res") or {}).get("node") == release else None)
        if key in self._stopped or r.state != "hold" or r.hold_reason != "nav_hold" \
                or not self._holds_for(release):
            return
        if not self.link.connected or getattr(self.link, "disconnect_pending", lambda: False)():
            if self._reconcile is not None and self._reconcile_event is None:
                # Keep a stable, local-only stop observation. It has not been
                # published and does not prove that the physical rear cleared.
                self._event_n += 1
                self._reconcile_event = {
                    'type': 'rear_clear', 'event_id': '%s-%d' % (self.session, self._event_n),
                    'robot_session': self.session, 'order_id': o['order_id'], 'seq': o['seq'],
                    'map_id': o['map_id'], 'stopped_at': release,
                    'cleared_resources': self.rules.cleared(o['nodes'], b.segment_start_i, b.release_i)}
            self.error = "event_unconfirmed"
            self._note("link_event_unconfirmed", order_id=o["order_id"], seq=o["seq"])
            return
        if getattr(self.nav, "_strict_repeat", False) and not self.link.connected:
            self.error = "event_unconfirmed"
            self._note("link_event_unconfirmed", order_id=o["order_id"], seq=o["seq"])
            return
        if (getattr(self.nav, "_strict_repeat", False)
                and getattr(self.link, "disconnect_pending", lambda: False)()):
            self.error = "event_unconfirmed"
            self._note("link_event_unconfirmed", order_id=o["order_id"], seq=o["seq"])
            return
        if preparing and b.at_final_release and not self._permit_pose():
            self.error = "pose_stop_unconfirmed"
            return
        previous_anchor = self._anchor
        self._stopped.add(key)
        self._anchor = (release, b.release_i, r.odo)
        self._event_n += 1
        ev = {"type": "rear_clear", "event_id": "%s-%d" % (self.session, self._event_n),
              "robot_session": self.session, "order_id": o["order_id"], "seq": o["seq"],
              "map_id": o["map_id"], "stopped_at": release,
              "cleared_resources": self.rules.cleared(o["nodes"], b.segment_start_i, b.release_i)}
        if self._reconcile is not None:
            self._reconcile_event = copy.deepcopy(ev)
        try:
            if getattr(self.nav, "_strict_repeat", False) or self._reconcile is not None:
                one_shot = getattr(self.link, "publish_event_once", None)
                accepted = one_shot(ev) if one_shot is not None else False
            else:
                accepted = self.link.publish_event(ev)
        except Exception:
            if not preparing and not getattr(self.nav, "_strict_repeat", False) and self._reconcile is None:
                raise
            self._stopped.discard(key)
            self._anchor = previous_anchor
            self.error = "event_unconfirmed"
            self._note("link_event_unconfirmed", order_id=o["order_id"], seq=o["seq"])
            return
        if ((preparing or getattr(self.nav, "_strict_repeat", False) or self._reconcile is not None)
                and (accepted is not True or getattr(self.link, "disconnect_pending", lambda: False)())):
            self._stopped.discard(key)
            self._anchor = previous_anchor
            self.error = "event_unconfirmed"
            self._note("link_event_unconfirmed", order_id=o["order_id"], seq=o["seq"])
            return
        final = b.at_final_release
        task = self._order_task.pop(o["order_id"], None) if final else None
        if final and preparing:
            self.preparation = Preparation(self.slot_driver, o["action_at_end"], self._permit_pose)
        elif task is not None:
            self._task = {"order": o, "task": task}
            self.tasks.start(task, getattr(self, "_now", None) or self.clock())
            self._note("link_task_start", order_id=o["order_id"], action=task.action, shelf=task.shelf,
                       slot=task.slot)
        elif final:
            b.mark_finished()
        self._note("link_stopped", order_id=o["order_id"], seq=o["seq"], node=release, final=final)

    # ---------- 선반 작업 ----------
    def permit_shelf_task(self):
        """Live vehicle and connection interlock for a currently parked task."""
        r, order = self.runner, self.book.current
        task = self._task
        if r is None or not isinstance(order, dict) or not isinstance(task, dict):
            return False
        spur = self.nav.spur or {}
        current = task.get('task')
        return (not self.error and self.rejected is None and not self._strict_disconnect_latched
                and not self._route_hold and self.link.connected and self.link.hold_ready
                and not getattr(self.link, 'disconnect_pending', lambda: False)()
                and not getattr(self.link, 'hold_pending', lambda: False)()
                and not r.finished and r.state == 'hold' and r.hold_reason == 'nav_hold'
                and getattr(r, '_end_lost', None) is False and getattr(r, '_parked', None) is not None
                and self._parking_target is not None and r.odo >= self._parking_target
                and getattr(r, '_sent', None) == (0., 0.) and self.book.at_final_release
                and task.get('order', {}).get('order_id') == order.get('order_id')
                and current is not None and spur.get('state') == 'parked'
                and spur.get('parent') == getattr(current, 'shelf', None)
                and spur.get('node') == self.nav.at_node == order.get('released_until'))

    def _permit_pose(self):
        r, order = self.runner, self.book.current
        spur = self.nav.spur or {}
        return (not self.error and self.rejected is None and not self._strict_disconnect_latched
                and not self._route_hold and self.link.connected and self.link.hold_ready
                and not getattr(self.link, "disconnect_pending", lambda: False)()
                and not getattr(self.link, "hold_pending", lambda: False)()
                and not r.finished and r.state == "hold" and r.hold_reason == "nav_hold"
                and getattr(r, "_end_lost", None) is False and getattr(r, "_parked", None) is not None
                and self._parking_target is not None and r.odo >= self._parking_target
                and getattr(r, "_sent", None) == (0., 0.) and self.book.at_final_release
                and spur.get("state") == "parked" and spur.get("parent") == order["action_at_end"]["shelf"]
                and spur.get("node") == self.nav.at_node == order["released_until"])

    def _ctx(self, now, o, shelf=None):
        self._msg_n += 1
        ids = self.tasks.slot_ids(shelf) if (shelf and hasattr(self.tasks, "slot_ids")) else None
        return {"session": self.session, "event_id": "%s-t%d" % (self.session, self._msg_n),
                "ts": round(now, 3), "order_id": o["order_id"], "map_id": o["map_id"], "slot_ids": ids}

    def _publish(self, kind, msg):
        f = getattr(self.link, "publish_" + kind, None)
        if f is None:
            self._note("link_publish_missing", kind=kind)
            return False
        return f(msg)

    def _step_task(self, now, frame):
        if self._task is None:
            return
        out = self.tasks.step(now, frame)
        if getattr(self.tasks, 'report_without_shelf', False) is True:
            # Preserve one event ID while retrying a failed enqueue. Unknown arm
            # state is reported as failure but the task stays latched in place.
            pending = self._task.get('pending_result')
            if pending is None:
                terminal = out is not None
                if out is None and not self._task.get('failure_reported'):
                    out = self.tasks.failure_report()
                if out is not None:
                    o = self._task['order']
                    ctx = self._ctx(now, o, out.task.shelf)
                    ctx['verification'] = self.tasks.verification
                    pending = (encode_result(out, ctx), terminal)
                    self._task['pending_result'] = pending
                    if not terminal:
                        self.error = out.reason
            if pending is None:
                return
            try:
                accepted = self._publish('task', pending[0]) is True
            except Exception:
                accepted = False
            if accepted:
                if pending[1]:
                    self._task = None
                    self.book.mark_finished()
                else:
                    self._task['failure_reported'] = True
                    self._task.pop('pending_result', None)
            return
        if out is None:
            return
        o = self._task["order"]
        for phase, view in (("before", out.before), ("after", out.after)):
            if view is not None:
                self._publish("shelf", encode_shelf(view, phase, self._ctx(now, o, view.shelf)))
        self._publish("task", encode_result(out, self._ctx(now, o, out.task.shelf)))
        self._note("link_task_done", order_id=o["order_id"], ok=out.ok, reason=out.reason, carrying=out.carrying)
        self._task = None
        self.book.mark_finished()

    def _watch_link(self, now):
        r, L = self.runner, self.link
        if r is None or r.finished:
            return
        if not L.connected:
            gone = L.disconnected_at
            if gone is None or now - gone < self.link_loss_s:
                return
            if self.error not in (None, "link_lost"):
                return
            if self.error is None:
                self._note("link_lost", state=r.state)
            self.error = "link_lost"
            # 라인 추종 중이면 바로, 회전·후진·주차 중이면 그 동작이 끝나는 대로 선다
            if r.state != "hold" and r.hold("link_lost"):
                self._note("link_lost_hold")
            return
        if self.error != "link_lost":
            return
        if self._route_hold or self._strict_disconnect_latched or getattr(self.nav, "_strict_repeat", False):
            # Keep the disconnect latched even if the link returns during a
            # pivot/reverse/park action that cannot stop immediately. As soon
            # as the runner can hold, stop it and require manual recovery.
            if r.state != "hold" and r.hold("link_lost"):
                self._note("link_lost_hold")
            return
        if r.state == "hold" and r.hold_reason == "link_lost":
            # 구간 가운데에 섰음: 남은 구간을 이어 갈지는 재동기화 규약이 정할 일(기본: 그대로 섬)
            if self.resume_after_reconnect and not getattr(self.nav, "_strict_repeat", False):
                self.error = None
                self._note("link_restored", resumed=True)
                r.resume()
        else:
            self.error = None       # 노드에 서 있다가 끊겼다 붙음: 잃은 것 없음
            self._note("link_restored", resumed=False)

    # ---------- 상태 메시지 ----------
    def status(self):
        r = self.runner
        if r is None:
            return "IDLE"
        if r.finished or self.error is not None:
            return "ERROR"
        if self._route_hold:
            return "MOVING"
        if self._task is not None or (self.preparation is not None and not self.book.finished):
            return "WORKING"
        if r.state == "hold":
            if r.hold_reason == "wait_order":
                return "IDLE"
            if r.hold_reason == "nav_hold":
                return "IDLE" if self.book.finished else "WAITING"
            return "ERROR"
        return "MOVING"

    def _behind_anchor(self):
        """Navigator 위치가 마지막으로 선 해제 노드보다 뒤인가. runner는 교차 판정 동안(합류 뒤 30cm)
        이벤트를 보류해서, 그 사이 Navigator 위치가 한두 노드 늦다. 중간 노드(via)에서 다시 출발할
        때도 다음 노드를 볼 때까지 via 앞 엣지에 머문다. 그때는 선 노드에서 잰 이동거리로 대신한다."""
        a, o = self._anchor, self.book.current
        if a is None or o is None or self.nav.route is None:
            return False
        return getattr(self.nav, "_route_pos", a[1]) < a[1] and a[1] < len(o["nodes"]) - 1

    def _anchor_estimate(self, odo):
        node, i, odo0 = self._anchor
        nodes = self.book.current["nodes"]
        eid = self._route_edge(node, nodes[i + 1])
        if eid is None:
            return node, None, nodes[i + 1], None, self.geom.node_pose(node), "node"
        return self._walk(eid, i, (odo - odo0) if odo is not None else 0.0)

    def _route_edge(self, a, b):
        m = self.nav.m
        es = [e for e in m.out.get(a, []) if m.edges[e]["to"] == b]
        if self.nav.allowed:
            es = [e for e in es if e in self.nav.allowed] or es
        return es[0] if es else None

    def _walk(self, eid, from_i, along):
        """주행 엣지 eid(경로 순번 from_i의 노드에서 출발) 위 along mm 지점. 엣지 끝을 넘으면 경로를 따라
        다음 엣지로 이어 가되 해제 노드에서 멈춘다(runner가 합류 뒤 이벤트를 보류하는 동안 Navigator
        위치가 늦는 것을 메움). along이 음수면(노드 판정 지점이 차체보다 앞) 엣지 시작 방향 반대로 뺀다.
        반환: (last, [from, to], next, 진행률, (x, y, th), src)."""
        m, b = self.nav.m, self.book
        route = b.current["nodes"] if b.current is not None else None
        release_i = b.release_i if b.current is not None else None
        i = from_i
        while True:
            e = m.edges[eid]
            L = e["len"] or 1.0
            if along < 0:
                h = self.geom.heading_at_start(eid)
                x, y = self.geom.nodes.get(e["from"], (None, None))
                if h is None or x is None:
                    return e["from"], [e["from"], e["to"]], e["to"], 0.0, None, None
                t = math.radians(h)
                return (e["from"], [e["from"], e["to"]], e["to"], 0.0,
                        (x + along * math.cos(t), y + along * math.sin(t), h), "interp")
            nxt_eid = None
            if along > L and route is not None and i is not None and release_i is not None \
                    and i + 1 < release_i and route[i + 1] == e["to"]:
                nxt_eid = self._route_edge(route[i + 1], route[i + 2])
            if nxt_eid is None:
                frac = max(0.0, min(1.0, along / L))
                return e["from"], [e["from"], e["to"]], e["to"], frac, self.geom.along(eid, frac), "interp"
            along -= L
            eid, i = nxt_eid, i + 1

    def _route_i(self, node):
        """경로에서 Navigator가 지난 순번 근처의 node 순번."""
        b = self.book
        if b.current is None or self.nav.route is None:
            return None
        nodes = b.current["nodes"]
        p = getattr(self.nav, "_route_pos", 0)
        for k in range(max(0, p - 1), min(len(nodes), p + 3)):
            if nodes[k] == node:
                return k
        return None

    def _pending_landmark(self):
        """A unique observed patch is usable before a merge becomes a map event."""
        color = getattr(self.runner, "pending_patch", None)
        if (not color or not self._observe_route or self.book.current is None
                or self.book.finished or getattr(self.nav, "_strict_repeat", False)):
            return None
        matches = [node for node, data in self.nav.m.nodes.items()
                   if data["kind"] == "patch" and data.get("color") == color]
        return matches[0] if len(matches) == 1 else None

    def state(self, now=None):
        now = self.clock() if now is None else now
        r, nav = self.runner, self.nav
        odo = r.odo if r is not None else None
        w = nav.where(odo) or {}
        landmark = self._pending_landmark()
        direction = w.get("dir")
        last, edge, nxt, frac, pose = w.get("last_node"), None, w.get("next_node"), None, None
        eid = w.get("edge")
        src = None
        sp = nav.spur
        departure = getattr(nav, "departure", None)
        if departure is not None:
            last, edge, nxt, frac, pose, src = departure.report(self.geom, odo)
        elif sp is not None and sp.get("state") == "parked":
            last, nxt = sp["node"], None
            p = self.geom.node_pose(sp["node"])
            if p is not None:
                pose, src = p, "node"
        elif sp is not None and sp.get("state") == "exiting" and not sp.get("exit_hyps"):
            # 스퍼 안에서 후진 중: 스퍼 끝을 떠나 갈림 지점(부모 패치)으로 가는 중
            last, nxt = sp["node"], sp["parent"]
            p = self.geom.node_pose(sp["node"])
            if p is not None:
                pose, src = p, "spur"
        elif sp is not None and sp.get("state") == "exiting":
            # 후진을 마치고 갈림 지점에서 본선 쪽으로 도는 중: 다음은 고른 본선 엣지의 끝
            last, nxt = sp["parent"], nav.m.edges[sp["exit_hyps"][0].edge]["to"]
            p = self.geom.node_pose(sp["parent"])
            if p is not None:
                pose, src = p, "spur"
        elif sp is not None and (sp.get("state") == "entering" or (
                sp.get("state") == "armed" and (w.get("last_node") == sp["parent"] or self.here() == sp["parent"]))):
            # 스퍼로 들어가는 중(갈림 지점을 지나 돌기 전에 다음 본선 엣지로 넘어간 것처럼 보이는 동안 포함)
            last, nxt = sp["parent"], sp["node"]
            p = self.geom.node_pose(sp["parent"])
            if p is not None:
                pose, src = p, "spur"
        elif (r is not None and r.state == "hold" and self.here() is not None
              and r.hold_reason in ("wait_order", "nav_hold")):
            last = self.here()
            nxt = None
            h = self.geom.heading_at_end(eid) if (eid and nav.m.edges[eid]["to"] == last) else None
            if h is None and eid:
                h = self.geom.heading_at_start(eid)
            p = self.geom.node_pose(last, h)
            if p is not None:
                pose, src = p, ("start" if self.book.current is None else "node")
        elif landmark is not None:
            # The camera has already reported this node. The buffered junction
            # still determines the approach and exit, so do not infer either.
            last, nxt, direction = landmark, None, None
        elif getattr(r, "route_observations", None) is not None and (
                getattr(r, "lost_s", 0.) > 0 or getattr(r, "hold_reason", None) == "line_lost"):
            # Preserve the observed anchor. A gap gives no new metric pose.
            if eid is not None:
                e = nav.m.edges[eid]
                edge = [e["from"], e["to"]]
        elif self._behind_anchor():
            last, edge, nxt, frac, pose, src = self._anchor_estimate(odo)
        elif eid is not None:
            e = nav.m.edges[eid]
            edge = [e["from"], e["to"]]
            if w.get("along_mm") is not None and w.get("edge_mm"):
                last, edge, nxt, frac, pose, src = self._walk(eid, self._route_i(e["from"]), w["along_mm"])
            elif last is None and self.start_node is not None:
                last = self.start_node
        out = {
            "ts": round(now, 3), "map_id": self.book.map_ref, "robot_session": self.session,
            "last_node": last, "edge": edge, "next_node": nxt,
            "progress": None if frac is None else round(frac, 3),
            "dir": direction,
            "pose": None if pose is None else {
                "x": round(pose[0], 1), "y": round(pose[1], 1),
                "th": None if pose[2] is None else round(pose[2], 1), "src": src},
            "status": self.status(),
            "battery": self.battery() if self.battery is not None else None,
            "order_id": None, "seq": None, "released_until": None,
            "error": self.error or (r.finish_reason if r is not None and r.finished else None),
            "rejected": self.rejected,
        }
        out.update(state_fields(self.tasks))
        if self.preparation is not None:
            out["task"] = self.preparation.info()
        arm = getattr(self.tasks, "arm", None)
        out["task_capabilities"] = {"observe": self.tasks is not None,
                                    "pick_place": callable(getattr(arm, "grip_fn", None))}
        if self._observe_route and (self.book.current is None or
                                    getattr(r, "route_observations", None) is not None):
            out["obs_id"] = self._obs_n
            out["hold_ready"] = getattr(self.link, "hold_ready", False)
            stop = getattr(r, "_stop_req", None)
            if stop and stop.get("reason") == "nav_hold" and out["status"] == "MOVING":
                out["braking_at"] = stop.get("node")
        if self.book.current is not None:
            o = self.book.current
            out.update({"order_id": o["order_id"], "seq": o["seq"], "released_until": o["released_until"]})
        return out
