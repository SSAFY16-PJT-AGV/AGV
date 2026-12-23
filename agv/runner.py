# -*- coding: utf-8 -*-
"""탐색 주행 한 스텝: 프레임 -> 인식 -> 이벤트 기록·탐색 결정 -> 모터 명령.

실물(explore.py)과 시뮬레이터(sim/mat/run_sim.py)가 같은 이 코드를 쓴다.

모드
    drive    라인을 따라 자율 주행하고 갈림길은 정책이 고른다(탐색: Explorer, 이동: nav.Navigator).
    ask      자율 주행하되 갈림길에서 멈추고 사람에게 방향을 묻는다(분기 선택이 불안할 때).
    passive  모터를 쓰지 않는다. 손으로 밀거나 다른 프로그램으로 조종하면서 검출·기록만 한다.
             이동거리를 모르므로 odo_mm은 null(빌더가 시간 x 속도로 대신 계산).
    lap      색 보정 전 첫 바퀴용. 갈림길은 늘 lap_side(기본 왼쪽)로, 급한 가지(V자)는 들어가지 않는다.
             매트를 시계 방향으로 돌면 바깥 큰 고리가 왼쪽이라 패치를 다 지난다. 막다른 길에 들어가면
             되돌아 나온다. 패치 색을 아직 모르므로 패치로 끝을 판단하지 않고, 갈라짐·합류·교차가
             나온 순서와 간격이 앞에서와 똑같이 되풀이되면(= 한 바퀴를 돌아옴) 멈춘다(LapWatch).
             색을 잡은 뒤의 확인 바퀴에도 쓴다(speedcal=True로 속도 보정을 켬).

X자 교차 처리
    merge가 나면 바로 기록하지 않고 잠시 보류한다(pending). 보류 중 나온 패치·스퍼 이벤트도
    뒤에 줄 세워 둔다. cross_window_mm 안에 선이 다시 갈라지는데, 비스듬한 쪽이 merge 때 내가 있던
    쪽(= 다른 선이 빠져나갈 쪽)이면 X자 교차로 보고 "cross" 이벤트를 남긴 뒤 곧은 선을 따라간다.
    아니면 보류했던 merge를 그대로 기록하고 보통 갈림길로 처리한다.

막다른 길(스퍼) 되돌아 나오기 (drive/ask 모드)
    갈림길·교차에서 고른 쪽으로 간 지 recover.window_mm 안에 선이 끝나면(조향 줄부터 위쪽 줄에
    선이 하나도 없고 아래쪽 줄에만 있음, 또는 선을 완전히 놓침) 막다른 길로 본다.
      1. 멈추고 "dead_end"를 기록한다(스퍼 길이 = 선 끝 - 갈림길 위치).
      2. 화면의 선 기울기로 방향을 잡으며 후진해 차체 중심을 갈림길 지점까지 되돌린다.
      3. 스퍼 반대쪽으로 제자리 회전하며 선이 화면 가운데에 오면 멈추고 다시 따라간다.
    탐색 정책은 그 갈림길을 막다른 길로 기억해, 다음에 만나면 다른 쪽으로 가고 "tee"로 기록한다.
    맵 빌더는 dead_end가 가리키는 갈림길(ref_seq)을 스퍼로 바꾼다.

급한 가지(V자) 들어가기 (drive/ask 모드)
    모서리 곡선 위에서 급하게 꺾여 나가는 가지는 조향 줄에서 갈라지는 모습이 보이지 않고,
    옆에서 들어와 내 선과 한 점(J)에서 만나는 선으로 보인다(합류와 같은 모양). JunctionTracker가
    "vee"(옆에서 들어와 빨리 붙고, 붙은 뒤 내 선이 그쪽으로 휨)를 내면 보통 갈림길처럼 탐색 정책이
    고른다. 그 가지를 고르면 차체 중심이 J에 올 때까지 따라간 뒤 그쪽으로 제자리 회전해 그 선을
    탄다. 안 고르면 J를 지날 때까지 갈림길 판정을 쉰다. 이 가지가 사실은 막다른 길이면 위의
    되돌아 나오기가 그대로 처리한다.

정지·대기 (이동 정책)
    정책에 pop_stop()이 있으면 이벤트마다 부른다. {pos, reason, hold}를 받으면 이동거리가 pos에 닿을 때
    (pos가 None이면 바로) 선다. hold면 끝내지 않고 대기 상태(state "hold")로 모터를 세운 채 기다리고,
    resume()을 부르면 다시 따라간다. 정책의 choose_split이 None이면 갈림길에 들어가기 전에 대기하고,
    재개할 때 다시 묻는다(V자도 같음).

스퍼 끝에 주차 (이동 정책)
    recover.park_at_turn을 쓰는 차량은 충전소 외의 T자 회전이 끝난 자리에 정차하고,
    다음 주문에서 후진 없이 바로 본선 복귀 회전을 한다. 나머지는 아래의 선 끝 주차를 쓴다.
    pop_stop()이 {type: enter_spur, via, pos, side}를 주면 스퍼로 들어간다. via가 tee(옆으로 뻗은 스퍼를
    지나는 중)면 차체 가운데가 갈림 지점 J(pos)에 올 때까지 가서 스퍼 쪽으로 제자리 회전해 스퍼를 탄다.
    via가 split이면 이미 스퍼 쪽 가지를 고른 것이다. spur_target()으로 목표를 조회하고, 선 끝의 이동과 지도
    거리를 확인한 뒤 끝에서 recover.park_back_mm 앞에 선다. 정차 검증을 마친 뒤에만 spur_arrived()로 도착을
    확정한다(state "park" -> 대기 또는 끝). 대기 중 resume()하면 후진으로 J까지 돌아와 반대쪽으로 회전해 본선을
    다시 타고, 정책의 spur_exited()를 부른다.

유턴 (이동 정책)
    pop_stop()이 {type: uturn, pos, side}를 주면 pos(없으면 지금)에서 side 쪽으로 제자리 회전해 왔던 선을
    거꾸로 탄다. 90도쯤에서 스퍼·다른 선에 걸려 멈추지 않도록, 화면에서 선이 다 사라지는 순간을 한 번 거친
    뒤에야 가운데에 온 선을 받는다. 마치면 정책의 uturned(odo)를 부른다.

이벤트 위치
    odo_mm은 판정한 바닥 지점 위치다(차체 위치 + geom.*_ahead_mm). 확정이 몇 프레임 늦게 나도
    처음 감지한 프레임의 위치를 쓴다.

회전 기록(trace.jsonl)
    trace_path를 주면 프레임마다 {ts, o, y, p, s}를 한 줄씩 남긴다. o는 이동거리(odo, mm),
    y는 좌우 모터 명령 차이를 적분한 값(speed_mm_s x (L - R) / base_speed x dt의 누적, mm),
    p는 그중 제자리 회전(pivot) 때 쌓인 몫이다. 회전각(rad) = y / 실효 궤도 폭(mm)이고 왼쪽이 빠르면
    +(위에서 볼 때 시계 방향). 궤도 차체는 미끄러져서 실효 폭이 실제 폭보다 크므로, 맵 빌더가
    같은 패치로 돌아온 고리(한 바퀴 = 360도)로 실효 폭을 맞춘 뒤 맵 모양을 계산한다(topo/shape.py).
"""
import collections
import io
import json
import math
import cv2
import numpy as np

from . import docking, tee_approach, tee_passage
from .linecam import (Follower, JunctionTracker, MappingJunctionTracker, PatchTracker,
                      RouteFork, TeeTracker, analyze)
from .speedcal import SpeedCal
from .spur_start import mainline_at_exit
from .topo import Explorer

MODES = ("drive", "ask", "passive", "lap")


class LapWatch(object):
    """색 없이 한 바퀴를 알아보기. 갈라짐(J)·합류(M)·교차(X) 이벤트의 종류와 간격이 앞에서 나온
    어떤 구간과 k개 연속으로 똑같이 다시 나오고, 그 사이가 min_lap_mm 이상이면 한 바퀴를 돈 것으로 본다.
    - 옆으로 짧게 나간 스퍼(tee)는 지날 때마다 보이기도 안 보이기도 해서 세지 않는다.
    - 들어갔다 되돌아 나온 막다른 길의 갈라짐은 지운다(다음 바퀴엔 tee로 나옴).
    - 앞부분에서 한두 개를 놓쳐도 되도록 처음 k개가 아니라 앞의 모든 구간과 비교한다.
    반환: 한 바퀴 길이(mm) 또는 None."""

    TOKENS = {"split": "J", "merge": "M", "cross": "X"}

    def __init__(self, k=5, min_lap_mm=1500.0, tol_rel=0.15, tol_mm=80.0):
        self.k, self.min_lap, self.tol_rel, self.tol_mm = k, min_lap_mm, tol_rel, tol_mm
        self.seq = []

    def add(self, type_, pos, fields=None):
        if type_ == "dead_end":
            if self.seq and self.seq[-1][0] == "J":
                self.seq.pop()
            return None
        tok = self.TOKENS.get(type_)
        if tok is None or pos is None:
            return None
        self.seq.append((tok, float(pos)))
        k = self.k
        n = len(self.seq)
        if n < 2 * k:
            return None
        last = self.seq[-k:]
        toks = [t for t, _ in last]
        for i in range(0, n - 2 * k + 1):
            win = self.seq[i:i + k]
            lap = last[0][1] - win[0][1]
            if lap < self.min_lap or [t for t, _ in win] != toks:
                continue
            ok = True
            for j in range(k - 1):
                g0 = win[j + 1][1] - win[j][1]
                g1 = last[j + 1][1] - last[j][1]
                if abs(g1 - g0) > max(self.tol_mm, self.tol_rel * abs(g0)):
                    ok = False
                    break
            if ok:
                return lap
        return None


class StallGuard(object):
    """돌라고 명령하는데 화면이 그대로면(궤도가 미끄러지지 못하고 모터가 멈춤) 모터 출력을 조금씩 올린다.

    실물 주행 세 번 모두, 바깥 궤도 0.4~0.6 / 안쪽 궤도 -0.2~0.1로 도는 명령에서 로봇이 멈춰 있었다
    (화면 변화가 정지 상태 수준). 직진(0.3/0.3)은 잘 갔다. 궤도 차량은 제자리·급회전에서 바닥과 비벼야 해서
    힘이 더 든다. 좌우 명령 차이가 클 때만 본다(곧은 선 위 직진은 화면이 거의 안 바뀌어도 정상)."""

    def __init__(self, c):
        self.c = c
        self.prev = None
        self.hist = []
        self.boost = 1.0
        self.stalled = False

    def motion(self, frame):
        g = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (80, 60), interpolation=cv2.INTER_AREA)
        g = g.astype(np.float32)
        d = None if self.prev is None else float(np.abs(g - self.prev).mean())
        self.prev = g
        return d

    def update(self, frame, cmd):
        """frame: 이번 프레임(직전 명령의 결과), cmd: 직전 명령. 반환: 이번 명령에 곱할 배율."""
        c = self.c
        d = self.motion(frame)
        if not c.get("enabled", True) or d is None:
            return self.boost
        turning = abs(cmd[0] - cmd[1]) >= c["turn_diff"] and max(abs(cmd[0]), abs(cmd[1])) >= c["min_cmd"]
        if not turning:
            self.hist = []
            self.stalled = False
            self.boost = max(1.0, self.boost - c["down"])
            return self.boost
        self.hist = (self.hist + [d])[-c["frames"]:]
        med = float(np.median(self.hist))
        if len(self.hist) >= c["frames"] and med < c["motion_thr"]:
            self.stalled = True
            self.boost = min(c["max_boost"], self.boost + c["up"])
        else:
            self.stalled = False
            if med >= 1.5 * c["motion_thr"]:
                self.boost = max(1.0, self.boost - c["down"])
        return self.boost


STALL_DEFAULT = {
    "enabled": True,
    "turn_diff": 0.2,       # 좌우 명령 차이가 이 이상일 때만 멈춤을 본다
    "min_cmd": 0.15,
    "frames": 10,           # 이만큼(0.5초) 화면 변화 중앙값이
    "motion_thr": 0.3,      # 이보다 작으면 멈춘 것(80x60 회색 평균 밝기 차. 멈춤 0.05~0.3, 움직임 0.5 이상)
    "up": 0.05,             # 멈춰 있는 동안 프레임마다 배율을 이만큼 올림
    "down": 0.01,           # 움직이면 프레임마다 이만큼 내림(필요한 힘 근처에 머물게 천천히)
    "max_boost": 1.8,
    "max_out": 0.95,        # 올린 뒤 모터 명령 최댓값
}


OPP = {"left": "right", "right": "left"}
RECOVER_DEFAULT = {
    "window_mm": 600,        # 갈림길에서 고른 뒤 이 거리 안에서 선이 끝나면 막다른 길
    "end_frames": 3,         # 선 끝 모양이 이만큼 이어져야 인정
    "reverse_speed": 0.18,   # 후진 모터 명령
    "k_slope": 0.04,         # 후진 중 선 기울기(줄당 px)로 방향 잡기
    "k_offset": 0.10,        # 후진 중 선 가로 위치 보정(작게)
    "back_extra_mm": 10,     # 갈림길 지점보다 이만큼 더 물러난다
    "pivot_speed": 0.22,     # 제자리 회전 모터 명령
    "pivot_center": 0.15,    # 선이 화면 가운데에서 이 비율 안이면 회전 끝
    "pivot_timeout_s": 8.0,
    "dock_timed_turn_s": None,  # opt-in: calibrated seconds by side
    "dock_center_frac": .025,  # control-row lateral error / image width
    "dock_skew_frac": .025,    # x drift over 20% of the image height / width
    "dock_yaw_deg": 3.,        # used only with a measured floor projection
    "dock_offset_mm": 10.,
    "dock_settle_s": .10,
    "dock_frame_timeout_s": .20,
    "park_timeout_s": 3.,
    "park_sticker": False,     # require a unique centered floor sticker at rest
    "suppress_mm": 40,       # 다시 따라가기 시작한 뒤 이 거리 동안 갈림길 판정 쉼
    "park_back_mm": 20,      # 스퍼 끝 주차: 차체 가운데를 선 끝에서 이만큼 앞에 세움
    "park_speed": 0.18,      # 선 끝을 본 뒤 주차 자리까지 곧게 갈 때 모터 명령
    "spur_approach_speed": 0.22,  # 목표 패치에서 T자 회전 지점까지의 전진 모터 명령 상한
}


class ExploreRunner(object):
    route_observations = None  # 빈 차 주문만. 영상 처리 중에는 발행하지 않는다.

    def __init__(self, cfg, logger, mode="drive", explorer=None, ask_fn=None,
                 speed_mm_s=150.0, robot_id="agv1", map_hint=None, trace_path=None, lap_side="left",
                 speedcal=None):
        assert mode in MODES
        assert lap_side in ("left", "right")
        self.lap_side = lap_side
        self.lap = LapWatch() if mode == "lap" else None
        self.lap_mm = None
        self.cfg = cfg
        self.log = logger
        self.mode = mode
        self.ex = explorer or Explorer()
        self.ask_fn = ask_fn
        self.speed_mm_s = float(speed_mm_s)   # 기본 속도의 실제 mm/s. 패치 길이를 알면 지날 때마다 다시 잼
        self.cal = SpeedCal(cfg, speed_mm_s)
        if mode == "passive":
            self.cal.enabled = False          # 손으로 밀 때는 모터 명령이 없음
        if mode == "lap" and speedcal is None:
            self.cal.enabled = False          # 첫 바퀴는 패치 색이 안 맞아 패치 가장자리를 믿을 수 없음
        if speedcal is not None and mode != "passive":
            self.cal.enabled = bool(speedcal)
        self.speed0 = float(speed_mm_s)       # 한 바퀴 알아보기(LapWatch)는 속도 보정과 상관없는 거리로
        self.u = 0.0                          # 적분한 모터 명령(기본 속도로 달린 초)
        self.yaw_mm = 0.0                     # 좌우 명령 차이 적분(mm). 회전각 = yaw_mm / 실효 궤도 폭
        self.pivot_yaw_mm = 0.0               # 그중 제자리 회전 몫
        self._trace = None
        self.patch = PatchTracker(cfg)
        # 탐색 중에는 관측 하나가 영구적인 지도 노드가 된다. 기존 지도 위
        # Navigator 주행과 수동 관측에는 탐색용 판정을 적용하지 않는다.
        mapping = mode == "drive" and isinstance(self.ex, Explorer)
        self.junc = MappingJunctionTracker(cfg) if mapping else JunctionTracker(cfg)
        self._route_fork = RouteFork(cfg)
        self._fork_frame = False
        self._fork_view = None
        self.tee = TeeTracker(cfg)
        self._passage = None
        self.v_plan = None          # 급한 가지로 들어갈 계획 {stop, side}
        self.vee_mute_until = -1e9  # 급한 가지를 판정한 뒤 J를 지날 때까지 갈림길 판정 쉼
        self.follow = Follower(cfg, mapping=mapping)
        self._through_visit = None
        self.steering_trace = None
        g = cfg.get("geom", {})
        self.ctrl_ahead = float(g.get("ctrl_ahead_mm", 0.0))
        self.patch_ahead = float(g.get("patch_ahead_mm", 0.0))
        self.odo = 0.0
        self.t = 0.0
        self.choice = None          # 지금 갈림길에서 명령한 쪽
        self.choice_t = 0.0
        self._hist = collections.deque(maxlen=16)   # (t, odo)
        self.split_onset = None     # (t, odo) 처음 갈라진 프레임
        self.pending = None         # 보류 중인 merge
        self.held = []              # 보류 중 나온 이벤트
        self.crossing = None        # 지금 지나는 X자 교차
        self.decision = None        # 마지막으로 고른 갈림길 {pos, side, kind, seq}
        self.split_as_tee = None    # 이번 갈림길이 이미 아는 막다른 길이면 그쪽(스퍼) 방향
        self._passing_tee = None    # 패치 위 T자와 겹치는 두 줄 (곁가지 방향, T자 확정 여부)
        self.state = "follow"       # follow | reverse | pivot | hold | park
        self._park = None           # 주차하러 가는 중 {target, j, side, res}
        self._parked = None         # {j, side, at_turn} 회전 지점에 남은 경우 후진 생략
        self.hold_reason = None
        self._stop_req = None       # 이동 정책이 요청한 정지 {pos, reason, hold, node}
        self._unstarted_disconnect_guard = None
        self._resume_split = None   # 갈림길 앞에서 대기 중이면 그 갈림길 시작 (t, odo)
        self._resume_vee = None     # V자 앞에서 대기 중이면 그 판정
        self.rc = dict(RECOVER_DEFAULT)
        self.rc.update(cfg.get("recover", {}))
        timed = self.rc.get("dock_timed_turn_s")
        if timed is not None:
            if (not isinstance(timed, dict) or not timed or not set(timed).issubset(("left", "right"))
                    or any(isinstance(timed[s], bool) or not isinstance(timed[s], (int, float))
                           or not math.isfinite(timed[s]) or timed[s] <= 0.
                           or timed[s] >= self.rc["pivot_timeout_s"] for s in timed)
                    or not 0. < self.rc["pivot_speed"] <= 1. or not self.rc.get("park_at_turn")):
                raise ValueError("dock_timed_turn_s requires calibrated seconds below pivot_timeout_s")
        self._floor = docking.floor_projection(cfg)
        self._dock = None
        self._dock_fault = False
        self._end_n = 0
        self._end_odo = None
        self._end_lost = False
        self._rev = None
        self.suppress_until = -1e9  # 되돌아 나온 직후 같은 갈림길을 다시 잡지 않게
        self.lost_s = 0.0
        self.lost_logged = False
        self.search_side = None     # 라인을 찾아 제자리 회전 중인 방향
        sc = dict(STALL_DEFAULT)
        sc.update(cfg.get("stall") or {})
        self.stall = StallGuard(sc)
        self._sent = (0.0, 0.0)     # 직전 프레임에 낸 명령(배율 적용 전)
        self._stall_logged = False
        self.finished = False
        self.finish_reason = None
        self.last_an = None
        self.last_cmd = (0.0, 0.0)
        self.log.log("start", self._odo(), robot=robot_id, mode=mode,
                     speed_mm_s=self.speed_mm_s, speedcal=self.cal.enabled,
                     base_speed=cfg["follow"]["base_speed"],
                     geom={"ctrl_ahead_mm": self.ctrl_ahead, "patch_ahead_mm": self.patch_ahead},
                     map_hint=map_hint)
        bind = getattr(self.ex, "bind_logger", None)    # 이동 정책의 판단 메모를 같은 로그에
        if bind is not None:
            bind(lambda msg, **kw: self.log.log("note", self._odo(), msg=msg, **kw))
        if trace_path and mode != "passive":   # 손으로 밀 때는 모터 명령이 없어서 회전을 모름
            self._trace = io.open(trace_path, "w", encoding="utf-8")
            self._trace.write(json.dumps({"trace": "agv-trace-v1", "base_speed": cfg["follow"]["base_speed"],
                                          "robot": robot_id,
                                          "patch_length_mm": cfg.get("patch", {}).get("length_mm")}) + u"\n")

    # ---------- 기록 ----------
    def _odo(self):
        return None if self.mode == "passive" else self.odo

    def _ago(self, k):
        """k프레임 전 (t, odo). 확정이 늦게 난 판정의 시작 시점."""
        if len(self._hist) >= k:
            return self._hist[-k]
        return (self.t, self.odo)

    def _ev(self, type_, when, ahead, **fields):
        t, odo = when
        return {"type": type_, "t": t + ahead / max(self.speed_mm_s, 1.0), "pos": odo + ahead,
                "fields": fields}

    def _dispatch(self, ev):
        """이벤트 하나를 기록하고 탐색 정책에 알린다."""
        if self.finished:
            return
        ts = self.log.clock() - (self.t - ev["t"])
        pos = None if self.mode == "passive" else ev["pos"]
        logged = self.log.log(ev["type"], pos, ts=ts, **ev["fields"])
        if ev.get("decision") is not None:
            ev["decision"]["seq"] = logged["seq"]
        p = ev["pos"]
        if self.lap is not None:
            # 모터 명령 적분(u) 기준 거리: 속도 보정으로 speed_mm_s가 바뀌어도 첫 바퀴와 간격이 같게
            p_u = (self.u - (self.odo - p) / max(self.speed_mm_s, 1.0)) * self.speed0
            lap = self.lap.add(ev["type"], p_u)
            if lap is not None:
                lap = lap * self.speed_mm_s / self.speed0     # 지금 속도 보정값으로 mm 환산
                self.log.log("note", self._odo(), msg="lap_closed", lap_mm=round(lap, 1),
                             tokens=u"".join(t for t, _ in self.lap.seq))
                self.lap_mm = lap
                self._finish("lap_closed")
                return
        if ev["type"] == "patch":
            self.ex.on_patch(ev["fields"]["color"], p)
            if self.ex.done and self.mode not in ("passive", "lap"):   # lap은 색을 아직 몰라 패치로 끝내지 않음
                self._finish("explore_" + str(self.ex.done_reason))
        elif ev["type"] == "merge":
            self.ex.on_merge(p)
        elif ev["type"] == "split":
            self.ex.on_split(ev["fields"]["choice"], p)
        elif ev["type"] == "cross":
            self.ex.on_cross(p)
        elif ev["type"] == "tee":
            side = ev["fields"].get("side")
            if "sighting" in ev:
                self.ex.on_tee(p, side=side, sighting=ev["sighting"])
            else:
                self.ex.on_tee(p, side=side)
        elif ev["type"] == "dead_end":
            if ev["fields"]["ref_kind"] == "split":
                self.ex.on_dead_end(ev["fields"]["side"], p)
        self._poll_policy()

    # ---------- 정지·대기(이동 정책) ----------
    def _poll_policy(self):
        pop = getattr(self.ex, "pop_stop", None)
        if pop is None or self.mode == "passive" or self.finished:
            return
        req = pop()
        if req is None:
            return
        if req.get("type") == "enter_spur":
            self._enter_spur(req)
            return
        if req.get("type") == "uturn":
            self._stop_req = None
            if req.get("pos") is None or req["pos"] <= self.odo:
                self._start_uturn(req["side"], req.get("prefer"))
            else:
                self.v_plan = {"stop": req["pos"], "side": req["side"], "kind": "uturn",
                               "prefer": req.get("prefer")}
                self.vee_mute_until = req["pos"] + 120.0
                self.log.log("note", self._odo(), msg="uturn_planned", at=round(req["pos"], 1),
                             side=req["side"], node=req.get("node"))
            return
        if req.get("pos") is None or req["pos"] <= self.odo:
            self._do_stop(req)
        else:
            self._stop_req = req
            self.log.log("note", self._odo(), msg="stop_planned", at=round(req["pos"], 1),
                         reason=req.get("reason") or req.get("type"), node=req.get("node"))

    def _do_stop(self, req):
        self._stop_req = None
        if req.get("hold"):
            self.state = "hold"
            self.hold_reason = req["reason"]
            self.cal.reset()
            self.last_cmd = (0.0, 0.0)
            self.log.log("note", self._odo(), msg="hold", reason=req["reason"], node=req.get("node"))
        else:
            self._finish(req["reason"])

    def _enter_spur(self, req):
        self._stop_req = None           # 스퍼를 못 찾을 때를 대비한 정지는 취소
        self._end_n, self._end_odo, self._end_lost = 0, None, False
        self._dock = None
        side, j = req["side"], req["pos"]
        self.log.log("note", self._odo(), msg="spur_enter", via=req.get("via"), side=side,
                     j=round(j, 1), late_mm=round(max(0.0, self.odo - j), 1))
        if req.get("via") == "tee":
            self.v_plan = {"stop": j, "side": side, "kind": "spur_in"}
            self.decision = {"pos": j, "side": side, "kind": "spur", "seq": None}
            if self.rc.get("park_at_turn") and self.ex.m.nodes[req["node"]]["purpose"] != "charging":
                self.decision["at_turn"] = req["node"]
            self.vee_mute_until = j + 120.0     # 회전 전까지 갈림길 판정 쉼

    def _start_uturn(self, side, prefer=None):
        self.state = "pivot"
        self.v_plan = None
        self.choice = None
        self.decision = None
        self._piv = {"t": 0.0, "away": False, "n": 0, "side": side, "kind": "uturn", "empty": False,
                     "prefer": prefer}
        self.log.log("note", self._odo(), msg="uturn_pivot", dir=side, prefer=prefer)

    def _reject_dock(self, detail, **observations):
        """Latch the route's existing fault stop without acknowledging a shelf."""
        self._dock_fault = True
        self._end_lost = True
        self._dock = self._park = self._parked = None
        self.decision = self.v_plan = self.search_side = None
        self.last_cmd = (0.0, 0.0)
        self.log.log("note", self._odo(), msg="dock_unconfirmed", detail=detail, **observations)
        self.ex.on_gap()
        self._do_stop({"reason": "line_lost", "hold": bool(getattr(self.ex, "hold_at_end", False)
                                                          or self.route_observations is not None)})
        return 0.0, 0.0

    def _split_target(self):
        if self.decision and self.decision.get("kind") == "split":
            return getattr(self.ex, "spur_target", lambda: None)()

    def _fresh_dock_frame(self, dt):
        # explore.py caps dt at 0.2, so equality can hide a longer delay.
        return 0. < dt < min(self.rc["dock_frame_timeout_s"], .2)

    def _approach_end(self, an, dt):
        """Keep observing the tip during the post-turn junction mute window."""
        if not self._fresh_dock_frame(dt):
            return self._reject_dock("stale_frame")
        track, d = self._dock, self.decision
        res = self.ex.spur_target()
        if not d or not res or not res.get("spur_mm") or self.ctrl_ahead <= 0:
            return self._reject_dock("missing_geometry")
        length = res["spur_mm"]
        if self.odo-d["pos"] >= length-self.rc["park_back_mm"]:
            return self._reject_dock("no_end_in_range")
        self.t += dt
        state = track.update(an, self.odo)
        if state == "lost":
            return self._reject_dock("stem_lost")
        if state == "passed" or (state == "near" and track.progress
                                  and track.near >= max(2, self.rc["end_frames"])):
            return self._start_park(d, res)
        # Avoid accelerating as the visible stem shortens. Preserve the
        # steering direction, never search or coast after losing the stem.
        x = track.last.x
        if state == "track":
            x = docking.stripe(an, an.ctrl_idx).x
            if d["kind"] == "split":
                x += 1.5*(x-track.last.x)
        self.follow.last_x = x
        v = self.rc["park_speed"]
        turn = max(-v, min(v, self.cfg["follow"]["kp"]*(2.*x/an.w-1.)))
        self._integrate(v+turn, v-turn, dt)
        return v+turn, v-turn

    def _start_park(self, d, res):
        crossing = self._dock.crossing
        self._end_odo, self._end_lost = crossing, False
        end_pos = crossing + self.ctrl_ahead
        length = res["spur_mm"]
        # A curved fork has no axle-on-junction pivot. Its split onset
        # is projected straight ahead, so the along-branch distance can
        # be shorter by part of the camera lookahead. Never extend travel.
        early = .35*length
        if d["kind"] == "split":
            early = max(early, min(.5*length, .5*self.ctrl_ahead))
        if not -early <= end_pos-d["pos"]-length <= .35*length:
            return self._reject_dock("end_out_of_range")
        # Never extend travel on the strength of the map alone.
        target = min(end_pos, d["pos"]+length) - self.rc["park_back_mm"]
        if target < self.odo:
            return self._reject_dock("past_target")
        self.state = "park"
        self._park = {"target": target, "j": d["pos"], "side": d["side"], "res": res,
                      "t": 0., "stopped": 0, "still": 0., "last": self._dock.last}
        self.decision = self._dock = None
        self._end_n = 0
        self.last_cmd = (0., 0.)
        self.log.log("note", self._odo(), msg="spur_end_seen", side=d["side"],
                     spur_mm=round(end_pos-d["pos"], 1), map_spur_mm=length, park_at=round(target, 1))
        return 0., 0.

    def _step_park(self, an, dt, frame):
        """A verified end may leave the camera's field during the final crawl."""
        k = self._park
        k["t"] += dt
        self.t += dt
        if k["t"] > self.rc["park_timeout_s"]:
            return self._reject_dock("park_timeout")
        if not self._fresh_dock_frame(dt):
            return self._reject_dock("stale_frame")
        if self.ex.spur_target() != k["res"]:
            return self._reject_dock("goal_changed")
        if k.get("at_turn"):
            # Once braked, observe settling only. Never resume a line search.
            if "still" in k:
                image = self.stall.prev
                if image is None or not 5. < float(image.mean()) < 250.:
                    return self._reject_dock("invalid_stop_image")
                if "scene" not in k or np.abs(image-k["scene"]).mean() > 2.:
                    k.update(scene=image, still=0., stopped=1)
                else:
                    k["still"] += dt
                    k["stopped"] += 1
                if k["stopped"] < 3 or k["still"] < self.rc["dock_settle_s"]:
                    return 0., 0.
            return self._finish_park(k)
        # Do not transfer tracking to an unrelated line after the end.
        if any(an.raw):
            base = docking.stripe(an, len(an.rows)-1)
            if self.odo >= k["target"] or any(an.raw[:an.ctrl_idx+1]):
                return self._reject_dock("conflicting_line")
            if not docking.retreating_tip(an, k["last"]):
                if not docking.connected(k["last"], base) or abs(base.x-an.w*.5) > .075*an.w:
                    return self._reject_dock("conflicting_line")
                k["last"] = base
            if self.odo-self._end_odo > self.ctrl_ahead*.5:
                return self._reject_dock("stationary_tip")
        else:
            k["last"] = None
        if self.odo < k["target"]:
            speed = self.rc["park_speed"]
            self._integrate(speed, speed, dt)
            return speed, speed
        self.last_cmd = (0., 0.)
        image = self.stall.prev
        if image is None or not 5. < float(image.mean()) < 250.:
            return self._reject_dock("invalid_stop_image")
        if "scene" in k and np.abs(image-k["scene"]).mean() > 2.:
            k["stopped"] = 0
            k["still"] = 0.
        k["scene"] = image
        if k["stopped"]:
            # Only frames after a zero command contribute to the settling time.
            if self.rc["park_sticker"]:
                mark = docking.red_square(frame)
                if (not mark or abs(mark[0]-.5) > .075 or
                        ("mark" in k and max(abs(a-b) for a, b in zip(mark, k["mark"])) > .01)):
                    return self._reject_dock("sticker_unverified")
                k["mark"] = mark
            k["still"] += dt
        k["stopped"] += 1
        if k["stopped"] < 3 or k["still"] < self.rc["dock_settle_s"]:
            return 0., 0.
        return self._finish_park(k)

    def _finish_park(self, k):
        res = self.ex.spur_arrived(k["side"])
        self._parked = {"j": k["j"], "side": k["side"]}
        if k.get("at_turn"):
            self._parked["at_turn"] = True
        self._park = None
        self.log.log("note", self._odo(), msg="spur_parked", node=res["node"])
        self._do_stop(res)
        return 0., 0.

    def _exit_spur(self):
        """선반으로 전진한 경우에만 후진해서 갈림 지점으로 돌아온다."""
        pk, self._parked = self._parked, None
        if pk.get("at_turn"):
            return self._start_exit_pivot(pk["side"], "spur_out")
        self.state = "reverse"
        self._rev = {"target": pk["j"] - self.rc["back_extra_mm"], "side": pk["side"], "t": 0.0,
                     "kind": "spur_out",
                     "limit_s": 3.0 + 2.5 * (self.odo - pk["j"] + 200) / max(self.speed_mm_s, 1.0)}
        self.follow.prev_err = 0.0
        self.log.log("note", self._odo(), msg="spur_out_reverse", target=round(self._rev["target"], 1))

    def policy_changed(self):
        """바깥에서 이동 정책의 목표를 바꿨을 때 부른다(주행 중 서버 주문으로 해제 노드가 늘어남 등).
        정책이 낸 정지 요청을 이벤트를 기다리지 않고 바로 받는다."""
        if not self.finished and self.state != "hold":
            self._poll_policy()

    def hold(self, reason):
        """바깥 사정(통신 끊김 등)으로 그 자리에 선다. 라인 추종 중일 때만 바로 서고(True),
        회전·후진·주차 중이면 False(그 동작이 끝난 뒤 다시 부르면 됨). 풀 때는 resume()."""
        if self.finished or self.state == "hold":
            return self.state == "hold"
        if self.state != "follow":
            return False
        self._do_stop({"reason": reason, "hold": True})
        return True

    def arm_unstarted_disconnect_guard(self, guard):
        """Fence the first step of an order accepted from a held state."""
        self._unstarted_disconnect_guard = guard

    def cancel_unstarted_motion(self, reason):
        """Cancel only a newly resumed plan before its first motor output."""
        self._unstarted_disconnect_guard = None
        self._stop_req = self.v_plan = self._piv = self._rev = None
        self._resume_split = self._resume_vee = None
        self.choice = self.decision = None
        self._passing_tee = None
        self._do_stop({"reason": reason, "hold": True})

    def resume(self):
        """대기를 풀고 다시 따라간다. 대기 중이 아니면 False."""
        if self.state != "hold" or self.finished or self._dock_fault:
            return False
        if self._parked is not None:
            hook = getattr(self.ex, "resumed", None)
            if hook is not None:
                hook()
            self.log.log("note", self._odo(), msg="resume")
            self._exit_spur()
            return True
        self.state = "follow"
        self.follow.prev_err = 0.0
        self.lost_s = 0.0
        self.lost_logged = False
        self.search_side = None
        hook = getattr(self.ex, "resumed", None)
        if hook is not None:
            hook()
        self.log.log("note", self._odo(), msg="resume")
        if getattr(self.ex, "_strict_repeat", False) and getattr(self.ex, "_uturn", None) is not None:
            # A branch observed before a scheduled U-turn cannot describe the
            # road after the robot turns; execute the turn before new choices.
            self._resume_split = self._resume_vee = None
        if self._resume_split is not None:
            onset, self._resume_split = self._resume_split, None
            self._decide_split(onset)
        elif self._resume_vee is not None:
            je, self._resume_vee = self._resume_vee, None
            self._on_vee(je)
        self._poll_policy()
        if (self.state == "follow" and self.choice is None and self.v_plan is None
                and getattr(self.ex, "departure", None) is None):
            self.follow.reacquire()
        return True

    @property
    def pending_patch(self):
        """합류·교차 판정 중 이미 관측 채널에 전달한 현재 주문의 패치."""
        if self.pending is None or self.route_observations is None:
            return None
        owner, color = self.pending.get("observed_patch", (None, None))
        return color if owner is self.route_observations else None

    def _emit(self, ev):
        if self.route_observations is not None and ev["type"] == "patch":
            # Keep the camera fix in the same buffer as the unresolved junction.
            # Both merge and crossing commit paths retire it with self.pending.
            color = ev["fields"]["color"]
            self.route_observations.patch(color)
            if self.pending is not None:
                self.pending["observed_patch"] = (self.route_observations, color)
        if self.pending is not None:
            self.held.append(ev)
            # 교차 판정으로 기록은 보류해도, 목표 패치면 정지 위치는 지금 정한다(늦으면 지나침)
            early = getattr(self.ex, "on_patch_early", None)
            if ev["type"] == "patch" and early is not None and self.mode != "passive":
                early(ev["fields"]["color"], ev["pos"])
                self._poll_policy()
            early = getattr(self.ex, "on_tee_early", None)
            if ev["type"] == "tee" and early is not None and self.mode != "passive":
                early(ev["pos"], ev["fields"].get("side"))
                self._poll_policy()
        else:
            self._dispatch(ev)

    def _flush_pending(self):
        if self.pending is None:
            return
        pend, held = self.pending, self.held
        self.pending, self.held = None, []
        self._dispatch(pend["ev"])
        for ev in held:
            self._dispatch(ev)

    def _finish(self, reason):
        if not self.finished:
            self._flush_pending()
            self.finished = True
            self.finish_reason = reason
            self.log.log("end", self._odo(), reason=reason, explorer=self.ex.status())
            self._write_trace()
            if self._trace is not None:
                self._trace.close()
                self._trace = None

    # ---------- 한 스텝 ----------
    def step(self, frame, dt):
        """Fence a newly resumed plan before returning its first motor output."""
        self.steering_trace = None
        guard = self._unstarted_disconnect_guard
        if guard is not None and guard():
            self.cancel_unstarted_motion("link_lost")
            return 0.0, 0.0
        result = self._step_unfenced(frame, dt)
        if guard is not None:
            if guard():
                self.cancel_unstarted_motion("link_lost")
                return 0.0, 0.0
            if any(result):
                self._unstarted_disconnect_guard = None
        return result

    def _step_unfenced(self, frame, dt):
        """프레임 하나 처리. 반환: (left, right) 모터 명령."""
        if self.finished:
            return 0.0, 0.0
        was_pivot = self.state == "pivot"
        timed_pivot = was_pivot and bool(self._piv.get("timed_s"))
        boost = self.stall.update(frame, self._sent) if self.mode != "passive" else 1.0
        left, right = self._step(frame, dt)
        if (self.steering_trace and (self.steering_trace["uncertain"] or self._approaching_spur())
                or self._dock is not None or self.state == "park"
                or timed_pivot or (was_pivot and (self._piv.get("braking") or self._piv.get("axle")))):
            # A stall observed on the previous command must not override
            # the new command's deliberate reduction in steering effort.
            boost = 1.0
        if self.stall.stalled and not self._stall_logged and boost >= 1.2:
            self._stall_logged = True
            self.log.log("note", self._odo(), msg="stall_boost", boost=round(boost, 2), cmd=[round(v, 2) for v in self._sent])
        elif not self.stall.stalled:
            self._stall_logged = False
        # 이번 명령이 제자리 회전인지(막다른 길 복귀 회전, 라인 찾기 회전): 회전 궤도폭을 따로 추정함
        pivot = was_pivot or (self.search_side is not None and self.lost_s > 0)
        if self.mode != "passive":
            dy = self.speed_mm_s * (left - right) / self.cfg["follow"]["base_speed"] * dt
            self.yaw_mm += dy
            if pivot:
                self.pivot_yaw_mm += dy
        self._write_trace()
        self._sent = (left, right)
        if boost > 1.0 and (left or right):
            m = self.stall.c["max_out"]
            return max(-m, min(m, left * boost)), max(-m, min(m, right * boost))
        return left, right

    def _write_trace(self):
        if self._trace is None:
            return
        self._trace.write(u'{"ts":%.3f,"o":%.1f,"y":%.1f,"p":%.1f,"s":"%s"}\n' % (
            self.log.clock(), self.odo, self.yaw_mm, self.pivot_yaw_mm, self.state[0]))

    def _step(self, frame, dt):
        # Only consecutive frames on the same mapped visit may be paired.
        departure = getattr(self.ex, "departure", None)
        if self.state != "follow" or departure is not None or self._dock is not None or not 0 < dt < .2:
            self.patch.interrupt()
        if self._route_fork.visit and (not self._fork_frame or not 0 < dt < .2):
            self._route_fork.reset()
        self._fork_frame = False
        prior, self._passage = self._passage, None
        an = analyze(frame, self.cfg)
        self.last_an = an
        if self.state == "hold":
            self.t += dt
            self.cal.reset()
            return 0.0, 0.0
        self._hist.append((self.t, self.odo))
        kc = self.cfg["junction"]["confirm_frames"]
        if self.state != "follow":
            self.cal.reset()
        else:
            res = self.cal.update(an, self.u, self.last_cmd, self.patch.active)
            if res is not None:
                self.speed_mm_s = self.cal.k
                self.log.log("note", self._odo(), msg="speed_cal", color=self.patch.active, **res)
        if self.state == "park":
            return self._step_park(an, dt, frame)
        if self.state == "reverse":
            return self._step_reverse(an, dt)
        if self.state == "pivot":
            return self._step_pivot(an, dt)
        if departure is not None:
            return departure.step(self, an, dt, frame)
        d = self.decision
        split = self._split_target()
        if split and self._dock is None:
            if not self._fresh_dock_frame(dt):
                return self._reject_dock("stale_frame")
            if not split.get("spur_mm") or self.ctrl_ahead <= 0:
                return self._reject_dock("missing_geometry")
            if self.odo-d["pos"] >= split["spur_mm"]-self.rc["park_back_mm"]:
                return self._reject_dock("no_end_in_range")
        if (split and self._dock is None and self.v_plan is None
                and self.odo >= d["pos"]-.6*self.ctrl_ahead):
            # A spur entered through a fork has no separate pivot state.
            center = docking.stripe(an, an.ctrl_idx)
            near = docking.stripe(an, len(an.rows)-1)
            if (center and near and abs(center.x-.5*an.w) < .10*an.w
                    and abs(center.x-near.x) <= .045*an.w):
                self._dock = docking.EndTrack()
        if self._dock is not None:
            return self._approach_end(an, dt)
        suppressed = self.odo < self.suppress_until
        expected_patch = getattr(self.ex, "expected_patch", None)
        visit = None
        if (expected_patch and self.mode == "drive" and self.state == "follow"
                and self.patch.active is None and not suppressed and self._fresh_dock_frame(dt)
                and not (self.choice or self.crossing or self.v_plan or self._stop_req
                         or self.pending or self.search_side or self._through_visit)):
            visit = expected_patch()
        color = self.patch.update(an, visit)
        if color:
            self._emit(self._ev("patch", self._ago(self.cfg["patch"]["on_frames"]), self.patch_ahead,
                                color=color))
        expected = getattr(self.ex, "expected_fork", None)
        fork_visit = None
        if (expected and self.mode == "drive" and not suppressed and not self.choice
                and not (self.crossing or self.v_plan or self._stop_req or self.patch.active
                         or self._through_visit or self._passing_tee or self.pending or self.search_side)
                and self.tee.armed and self.odo >= self.vee_mute_until and 0 < dt < .2):
            fork_visit = expected()
        active_fork = self.junc.in_split and (self.junc.last_onset or {}).get("route_side")
        self._fork_view = self._route_fork.measure(an) if active_fork or fork_visit else an
        jevents = self.junc.update(self._fork_view, self.follow.last_x)
        if suppressed:
            # 막 되돌아 나와 다시 따라가기 시작함: 방금 지난 갈림길·스퍼를 다시 잡지 않는다
            # 유턴 직후 선택할 갈래의 시작점이 억제 구간 안에 있을 수 있다.
            # 판정은 버리되 억제 종료 후에도 두 띠가 계속 벌어지는지 확인한다.
            pivot = getattr(self, "_piv", None)
            self.junc.reset(keep_opening=bool(self.choice and pivot and pivot.get("kind") == "uturn"))
            if self._stop_req is not None and self.odo >= self._stop_req["pos"]:
                self._do_stop(self._stop_req)
            if self.finished or self.state == "hold":
                return 0.0, 0.0
            return self._drive(an, dt)

        approach = getattr(self.ex, "spur", None)
        expected_side = approach["side"] if approach and approach["state"] == "armed" else None
        confirmed_patch = None
        if (expected_side and self.pending is None and self.mode != "passive"
                and (self._stop_req or {}).get("type") == "spur_deadline"
                and self.odo < self._stop_req["pos"] and self.patch.active is not None):
            if self.ex.confirmed_spur_patch(self.patch.active) and self.patch.supports_active(an):
                confirmed_patch = self.patch.active
        # The map and live patch identify the turn. Independently time the
        # branch crossing so a fleeting T shape need not be classified twice.
        passage = reference = None
        calibrated = self.cfg.get("geom", {}).get("tee_patch_length_mm") is not None
        strong_patch = (confirmed_patch is not None and
                        an.patch_fracs.get(confirmed_patch, 0.) >= self.cfg["patch"]["on_frac"])
        printed = self.patch.approach_region(an) if confirmed_patch and not strong_patch else None
        if ((strong_patch or printed is not None) and self.tee.armed and calibrated
                and not (self.crossing or self.choice or self.v_plan)
                and self._fresh_dock_frame(dt)):
            visit = self.ex.mapped_spur_visit(confirmed_patch)
            if visit and visit["side"] in ("left", "right"):
                self._passage, passage = tee_passage.observe(
                    an, self.cfg, visit, confirmed_patch, self.follow.last_x, self.t, self.odo,
                    prior, printed=printed)
        tee = self.tee.update(an, self.follow.last_x, self.junc.lw, expected_side, confirmed_patch)
        # The two fragments of a bar can open a provisional split. Keep
        # measuring while it is unresolved, but never commit through it.
        if passage and not tee and not self.junc.in_split:
            reference, self.tee.last = passage
            self.tee.armed, self.tee._off, self.tee._n = False, 0, 0
            tee = {"type": "tee", "side": expected_side}
        if tee and calibrated and expected_side and tee_passage.two_arms(an):
            return self._reject_dock("conflicting_branches")
        # A route is permission to corroborate a fork, never visual evidence
        # by itself. Leave the normal detector and release policy in charge.
        if fork_visit and not tee and self.tee.armed:
            self._fork_frame = True
            self._route_fork.observe(self._fork_view, self.junc, fork_visit, self.follow.last_x)
        if self.route_observations is not None:
            active = self.junc.in_split or any(e["type"] == "split" for e in jevents)
            overlap = (self.patch.active is not None or not self.tee.armed
                       or any(e["type"] == "merge" for e in jevents))
            self.route_observations.row(self._fork_view.rows[an.ctrl_idx][1], active, overlap)
        if tee:
            # A preview is evidence of approach, not the axle reference.
            measure = self.tee.last or {}
            count = self.cfg["tee"]["confirm_frames"]
            if measure.get("preview"):
                count = max(1, count-1)
            when = reference or self._ago(count)
            ev = self._ev("tee", when, self.ctrl_ahead,
                          side=tee["side"], measure=self.tee.last)
            # 카메라가 T자를 확정한 현재 위치와 차축이 회전할 위치를 구별한다.
            # 보류된 교차, 소실된 패치, 색이 겹친 장면에는 적용하지 않는다.
            # 흐려진 패치로는 기존 회전 거리 제한을 연장하지 않는다.
            if (strong_patch and expected_side == tee["side"]
                    and self.odo <= ev["pos"] <= self.odo + self.ctrl_ahead):
                ev["sighting"] = (self.odo, confirmed_patch)
            self._emit(ev)
            if (self.v_plan and self.v_plan.get("kind") == "spur_in"
                    and self.v_plan["side"] == tee["side"]):
                if calibrated or measure.get("oblique") or measure.get("surface"):
                    width = tee_approach.stem_width(an, measure, self.follow.last_x, self.junc.lw)
                    self.v_plan["approach_width"] = width
                    self.follow.last_x = measure.get("stem_x", self.follow.last_x)
                    self.follow.prev_err = None
                    if calibrated:
                        if not confirmed_patch or not width:
                            return self._reject_dock("missing_tee_reference")
                        try:
                            self.v_plan["axle"] = tee_approach.AxleApproach(
                                self.cfg, confirmed_patch, ev["pos"]-self.ctrl_ahead,
                                self.ctrl_ahead, width,
                                pivot_in_place=bool(self.rc.get("dock_timed_turn_s")
                                                    and (self.decision or {}).get("at_turn")))
                        except (TypeError, ValueError):
                            return self._reject_dock("invalid_tee_geometry")

        muted = self.odo < self.vee_mute_until or "axle" in (self.v_plan or {})
        if muted:
            jevents = []
            self.junc.in_split = False
        elif self._passing_tee is not None:
            jevents = self._resolve_patch_tee(jevents, tee)

        # 1 -> 2: 교차인지 갈림길인지 판단
        if not muted and self.junc.just_changed and self.junc.state == "two":
            onset = self._ago(kc)
            ons = self.junc.last_onset or {}
            pend = self.pending
            if pend is not None and onset[1] - pend["odo"] <= self._window():
                if self._is_crossing(pend, ons):
                    # 다른 선이 들어온 쪽의 반대편으로 빠져나감 -> X자 교차. 곧은 선(반대쪽)을 따라간다
                    self.crossing = {"from_side": OPP[pend["side"]], "onset": ons}
                    self.junc.in_split = True
                    self.choice = OPP[pend["side"]]     # 선이 서로 자리를 바꾸므로 내 선은 반대편
                    self.choice_t = self.t
                    mid = ((pend["t"] + onset[0]) / 2.0, (pend["odo"] + onset[1]) / 2.0)
                    ev = self._ev("cross", mid, self.ctrl_ahead, from_side=self.crossing["from_side"],
                                  onset=ons)
                    # 교차 위에 스퍼가 겹쳐 있으면 엉뚱한 선으로 갈 수 있으므로 되돌아 나올 기준으로 삼는다
                    self.decision = {"pos": onset[1] + self.ctrl_ahead, "side": self.choice,
                                     "kind": "cross", "seq": None}
                    ev["decision"] = self.decision
                    held = self.held
                    self.pending, self.held = None, []
                    self._dispatch(ev)
                    for h in held:
                        self._dispatch(h)
            spur = self._patch_tee_side(an, tee) if self.junc.in_split else None
            self._flush_pending()
            if self.junc.in_split and self.crossing is None:
                self.split_onset = onset
                if spur and self.state == "follow":
                    # 좌우를 미리 강제하면 다음 프레임의 T자 인식 기준점까지 바뀐다.
                    # 본선은 원래 추종기에 맡기고 갈림길 선택은 보류한다.
                    self._passing_tee = (spur, not self.tee.armed)
                    self.log.log("note", self._odo(), msg="patch_tee", color=self.patch.active,
                                 side=spur)
                elif self.choice is None and self.mode != "passive":
                    if self.state == "hold":
                        self._resume_split = onset      # 대기 중: 재개할 때 새 목표로 고른다
                    else:
                        self._decide_split(onset)

        for je in jevents:
            if je["type"] == "vee":
                # 현장 확인용: 모드와 상관없이 본 것은 남긴다(passive·영상 재생에서도 값 확인 가능)
                self.log.log("note", self._odo(), msg="vee_seen", side=je["side"], cont=je.get("cont"),
                             frames=je.get("frames"), gaps=je.get("gaps"))
                if (self.mode != "passive" and self.choice is None and self.v_plan is None
                        and self.crossing is None and je["side"] is not None):
                    self._flush_pending()
                    if self.state == "hold":
                        self._resume_vee = je
                    else:
                        self._on_vee(je)
                continue
            if je["type"] == "split":
                if self.crossing is not None:
                    self.crossing = None        # 교차를 다 지남(이미 cross로 기록)
                else:
                    self._emit_split(je["side"])
                self.split_onset = None
                self.choice = None
            else:
                self._flush_pending()
                when = self._ago(kc)
                self.pending = {"t": when[0], "odo": when[1], "side": je["side"],
                                "slopes": je.get("slopes"),
                                "ev": self._ev("merge", when, self.ctrl_ahead, from_side=je["side"])}
        if self.pending is not None and self.odo - self.pending["odo"] > self._window():
            self._flush_pending()
        if self.finished or self.state == "hold":
            return 0.0, 0.0

        # 갈래로 보였지만 실제로 갈라지지 않았으면(오검출) 선택을 버린다
        if (self.choice is not None and not self.junc.in_split and self.junc.state == "one"
                and self.t - self.choice_t > self.cfg["junction"].get("choice_timeout_s", 3.0)):
            self.log.log("note", self._odo(), msg="choice_without_split", cmd=self.choice)
            self.choice = None
            self.crossing = None

        if self.mode != "passive" and self._dead_end_seen(an, dt):
            self._start_recover()
            return 0.0, 0.0
        if self._stop_req is not None and self.odo >= self._stop_req["pos"]:
            req, self._stop_req = self._stop_req, None
            if req.get("type") == "spur_deadline":
                hook = getattr(self.ex, "spur_missed", None)    # 스퍼를 못 봄: 정책이 다시 돌지 설지 정함
                self.log.log("note", self._odo(), msg="spur_deadline", node=req.get("node"))
                if hook is not None:
                    hook()
                self._poll_policy()
            else:
                self._do_stop(req)
            if self.finished or self.state == "hold":
                return 0.0, 0.0
        if self.state == "park":
            return 0.0, 0.0
        axle = (self.v_plan or {}).get("axle")
        if axle:
            if not self._fresh_dock_frame(dt):
                return self._reject_dock("stale_frame")
            if self.follow.last_x is None:
                return self._reject_dock("approach_stem_lost")
            pending = axle.stop is None
            fault = axle.update(an, self.odo, dt, self.follow.last_x)
            if fault:
                return self._reject_dock(fault)
            if axle.stop is None:
                return self._drive(an, dt)
            if pending:
                self.v_plan["stop"] = axle.stop
                self.log.log("note", self._odo(), msg="tee_axle", ratio=round(axle.ratio, 3),
                             stop=round(axle.stop, 1), arc_mm=round(axle.arc, 1))
        if self.v_plan is not None and self.odo >= self.v_plan["stop"]:
            kind = self.v_plan.get("kind", "vee")
            timed = (self.rc.get("dock_timed_turn_s") if kind == "spur_in"
                     and (self.decision or {}).get("at_turn") else None)
            if timed and (not axle or axle.stop is None or not (self.decision or {}).get("at_turn")):
                return self._reject_dock("timed_turn_missing_patch_center")
            if timed and self.v_plan["side"] not in timed:
                return self._reject_dock("timed_turn_unmeasured_side")
            if axle and axle.track(self.tee, an, self.follow.last_x, self.v_plan["side"]) is None:
                return self._reject_dock("approach_stem_lost")
            if kind == "uturn":
                self._start_uturn(self.v_plan["side"], self.v_plan.get("prefer"))
                return 0.0, 0.0
            self.state = "pivot"
            self._piv = {"t": 0.0, "away": False, "n": 0, "side": self.v_plan["side"], "kind": kind}
            if timed:
                self._piv.update(timed_s=timed[self.v_plan["side"]], timed_elapsed=0., timed_started=False)
            if axle:
                self._piv["axle"] = axle
                axle.arc = max(0., axle.arc-(self.odo-axle.stop)*axle.ratio)
            self.log.log("note", self._odo(), msg=kind + "_pivot", dir=self.v_plan["side"])
            self.v_plan = None
            return 0.0, 0.0
        return self._drive(an, dt)

    def _through_patch(self):
        """Only a confirmed through visit can exclude a shelf arm from steering."""
        through = getattr(self.ex, "through_patch", None)
        if (not through or self.mode != "drive" or self.state != "follow"
                or self.choice or self.crossing or self.v_plan or self._stop_req
                or getattr(self.ex, "departure", None) is not None):
            return None
        return through(self.patch.active)

    def _patch_tee_side(self, an, tee):
        """패치와 지도, 조향 줄의 관측이 같은 곁가지를 가리키는지 확인한다."""
        nav, color = self.ex, self.patch.active
        intent = self._through_patch()
        if (not intent or nav._strict_repeat or self.pending
                or an.patch_fracs.get(color, 0) < self.cfg["patch"]["off_frac"]):
            return None
        node, outgoing, side = intent
        edge = nav.m.edges[outgoing]
        nxt, direction = edge["to"], edge["dir"]
        if nav.m.kind(nxt) == "merge" and nav.m.kind_seen(nxt, direction) == "split":
            # 역방향 합류점은 패치에 겹친 실제 분기일 수 있다.
            return None
        if tee:
            return side if tee["side"] == side else None
        if self.tee._side_seen == side and (self.junc.last_onset or {}).get("slanted") == side:
            return side
        return None

    def _resolve_patch_tee(self, events, tee):
        side, confirmed = self._passing_tee
        if tee and tee["side"] == side:
            confirmed = True
            self._passing_tee = (side, True)
        if self.junc.state == "one":
            self._passing_tee = None
            if confirmed:
                # 같은 T자가 갈라졌다 합쳐진 것처럼 보인 경우 중복 보고하지 않는다.
                self.split_onset = None
                return [e for e in events if e["type"] not in ("split", "merge")]
        elif not confirmed and self.tee._side_seen != side:
            self._passing_tee = None
            self._decide_split(self.split_onset)
        return events

    def _decide_split(self, onset):
        """갈라지기 시작함: 정책에 갈 쪽을 묻는다. None이면 갈림길에 들어가기 전에 대기."""
        if self.state != "follow":
            return                  # 같은 프레임에 회전·주차를 시작함: 다시 따라갈 때 새로 본다
        sp = getattr(self.ex, "spur", None)
        if sp and sp["state"] == "armed" and not self.junc.visible_spur_split(sp["side"]):
            # Leave the scheduled stop and tee detector intact. Retire this
            # pair so its later disappearance cannot emit a split either.
            self.split_onset = None
            self.junc.reset()
            return
        # A fork can open while the preceding patch is still in view. The
        # normal tracker has already confirmed it, so bind its arms to the
        # released visit even when patch overlap blocked early detection.
        expected = getattr(self.ex, "expected_fork", None)
        visit = expected() if expected and self.mode == "drive" and self.junc.in_split else None
        suggestion = self.ex.choose_split(onset[1] + self.ctrl_ahead)
        dead = self.ex.known_dead()
        if suggestion is None:
            self._resume_split = onset
            self._poll_policy()
            if self._stop_req is not None:
                return  # follow to the requested junction before stopping
            if self.state != "hold":            # 정책이 정지를 안 줬으면 그냥 기본 방향
                self._resume_split = None
                suggestion = "left"
            else:
                return
        if dead:
            self.split_as_tee = dead          # 아는 막다른 길: 묻지 않고 반대쪽
            self.choice = suggestion
        elif self.mode == "ask" and self.ask_fn is not None:
            self.choice = self.ask_fn(suggestion) or suggestion
        elif self.mode == "lap":
            self.choice = self.lap_side
        else:
            self.choice = suggestion
        if visit and visit[-1] == self.choice and self.junc.last_onset:
            self.junc.last_onset["route_side"] = self.choice
        self.choice_t = self.t
        if not dead:
            self.decision = {"pos": onset[1] + self.ctrl_ahead, "side": self.choice,
                             "kind": "split", "seq": None}
        self._poll_policy()

    def _on_vee(self, v):
        """급한 가지를 찾음: 탐색 정책이 고르게 하고, 그 가지면 J에서 회전할 계획을 세운다."""
        if (getattr(self.ex, "spur", None) or {}).get("state") == "armed":
            # A closing pair alone has no verified outgoing spur.
            return
        side = v["side"]
        raw_v = v
        v = dict(v, j_mm=self.ctrl_ahead)     # 붙은 순간 만나는 점(J)이 조향 줄 위에 있었다
        when = self._ago(self.cfg["junction"]["confirm_frames"])
        j_pos = when[1] + v["j_mm"]
        suggestion = self.ex.choose_split(j_pos)
        dead = self.ex.known_dead()
        if suggestion is None:
            self._resume_vee = raw_v
            self._poll_policy()
            if self.state == "hold" or self._stop_req is not None:
                return
            self._resume_vee = None
            suggestion = "left"
        if dead:
            choice = suggestion
        elif self.mode == "ask" and self.ask_fn is not None:
            try:
                choice = self.ask_fn(suggestion, hint=u"급한 가지(V자)가 %s에 있음" % (
                    u"오른쪽" if side == "right" else u"왼쪽")) or suggestion
            except TypeError:
                choice = self.ask_fn(suggestion) or suggestion
        elif self.mode == "lap":
            choice = "left" if side == "right" else "right"     # 급한 가지는 들어가지 않음
        else:
            choice = suggestion
        self.vee_mute_until = j_pos + 120.0
        if dead:
            self._emit(self._ev("tee", when, v["j_mm"], side=dead, known_dead=True, vee=v))
            return
        ev = self._ev("split", when, v["j_mm"], choice=choice, cmd=choice, vee=v)
        if choice == side:
            self.v_plan = {"stop": j_pos, "side": side}
            self.decision = {"pos": j_pos, "side": choice, "kind": "split", "seq": None}
            ev["decision"] = self.decision
        self._emit(ev)

    def _steering_visit(self):
        """Keep the outgoing track until a single continuous line takes over."""
        intent = self._through_patch()
        if intent:
            if self._through_visit and intent != self._through_visit:
                self.follow.track.reset()
                self.follow.prev_err = None
            return intent, False
        # Losing colour alone does not establish that we are clear of a tee.
        # Any explicit manoeuvre or a new observation ends this handoff.
        if (self._through_visit and self.follow.track.side and not self.patch.active
                and not self.choice and not self.crossing and not self.v_plan
                and not self._stop_req and self.state == "follow"):
            return self._through_visit, True
        return None, False

    def _approaching_spur(self):
        """From the destination patch until the drive axle reaches the tee."""
        return (self.pending is None and
                ((self._stop_req or {}).get("type") == "spur_deadline"
                 or (self.v_plan or {}).get("kind") == "spur_in"))

    def _drive(self, an, dt):
        self.t += dt
        intent, handoff = self._steering_visit()
        node, edge, side = intent or (None, None, None)
        approach = (self.v_plan or {}).get("approach_width")
        if side or approach:
            self.search_side = None
        old = self.follow.last_x
        if approach:
            axle = self.v_plan.get("axle")
            x = (axle.track(self.tee, an, old, self.v_plan["side"]) if axle else
                 self.tee.approach_x(an, old, self.v_plan["side"], approach))
            if x is None and axle:
                return self._reject_dock("approach_stem_lost")
            self.follow.uncertain = x is None
            self.follow.switched = False
            if x is None:
                self.follow.prev_err = None
                self.follow.missed += 1
            else:
                self.follow.last_x, self.follow.missed = x, 0
        else:
            view = an
            if (self.choice and self.junc.in_split and not self.crossing
                    and (self.junc.last_onset or {}).get("route_side") == self.choice):
                view = self._route_fork.steering(self._fork_view or an, self.choice, self.junc)
            x = self.follow.target(view, self.choice, self.junc.lw, near_only=bool(self.search_side),
                                   through_side=side, handoff=handoff)
        track = self.follow.track
        self._through_visit = intent
        if handoff and x is not None and not track.excluded:
            self._through_visit = None
        mode = "branch" if self.choice else "follow"
        if approach:
            mode = "spur_approach"
            side = self.v_plan["side"]
        elif side:
            mode = "handoff" if handoff else "through"
        self.steering_trace = dict(
            mode=mode,
            node=node, edge=edge, side=side, choice=self.choice, previous=old, target=x,
            row=track.row, candidates=track.candidates, excluded=track.excluded,
            reason=track.reason if intent else ("lost" if x is None else "selected"),
            switched=self.follow.switched, uncertain=x is None or self.follow.uncertain)
        fc = self.cfg["follow"]
        if x is None:
            if self.lost_s == 0.0 and self.mode != "passive" and not side:
                # 급커브로 라인이 화면 옆으로 나갔으면 그쪽으로 제자리 회전하며 찾는다
                self.search_side = self.follow.search_direction()
                if self.search_side:
                    self.log.log("note", self._odo(), msg="line_search", dir=self.search_side,
                                 last_x=round(self.follow.last_x, 1))
            self.lost_s += dt
            limit = fc.get("search_timeout_s", 4.0) if self.search_side else fc["lost_timeout_s"]
            if self.lost_s >= limit and not self.lost_logged:
                self.lost_logged = True
                self._flush_pending()
                self.log.log("gap", self._odo(), reason="line_lost")
                self.ex.on_gap()
                if self.mode != "passive":
                    # A connected vehicle must keep publishing while stopped.
                    # A gap never grants a new route or acknowledges arrival.
                    if self.route_observations is None or not self.hold("line_lost"):
                        self._finish("line_lost")
                    return 0.0, 0.0
        else:
            if self.search_side:
                self.log.log("note", self._odo(), msg="line_search_done", dir=self.search_side,
                             s=round(self.lost_s, 2))
                self._reset_tracking()
                self.search_side = None
            self.lost_s = 0.0
            self.lost_logged = False

        if self.mode == "passive":
            # 실제 이동거리는 모르므로 기록하지 않지만(odo_mm null), 교차 판정 창 등 내부 비교용으로
            # 명목 속도만큼 늘린다.
            self.odo += self.speed_mm_s * dt
            return 0.0, 0.0
        if x is None and self.search_side:
            w = self.rc["pivot_speed"]
            left, right = (-w, w) if self.search_side == "left" else (w, -w)
        elif x is None and (side or self.follow.reacquiring):
            left, right = 0.0, 0.0
        elif x is None and self.lost_s > 0:
            left, right = self.last_cmd[0] * 0.8, self.last_cmd[1] * 0.8  # 잠깐 놓치면 관성 유지
        else:
            left, right = self.follow.command(x, an.w, dt)
        if self._approaching_spur():
            if approach:
                # A transverse bar must never reverse one track before the turn.
                left, right = max(0., left), max(0., right)
            # Give the camera more observations per mm. Scale both tracks
            # together to keep the steering radius and integrate that command.
            speed = (left+right)*.5
            limit = self.rc["spur_approach_speed"]
            if speed > limit > 0.:
                scale = limit/speed
                inner = min(left, right)
                if fc.get("min_track") and inner > 0.:
                    scale = max(scale, min(1., fc["min_track"]/inner))
                left, right = left*scale, right*scale
        elif self._split_target():
            if x is None:
                return self._reject_dock("split_stem_lost")
            # Preserve differential steering but leave more time to line up
            # during a curved entry before the short terminal tape ends.
            cut = max(0., (left+right)*.5-self.rc["park_speed"]*2./3.)
            left, right = left-cut, right-cut
            center = docking.stripe(an, an.ctrl_idx)
            base = docking.stripe(an, len(an.rows)-1)
            if (center and base and abs(center.x-x) < .05*an.w
                    and abs(center.x-base.x) < .1*an.w):
                v = (left+right)*.5
                turn = (left-right)*.5 + 3.*fc["kp"]*(center.x-base.x)/an.w
                turn = max(-self.rc["pivot_speed"], min(turn, self.rc["pivot_speed"]))
                left, right = v+turn, v-turn
        self._integrate(left, right, dt)
        return left, right

    def _integrate(self, left, right, dt):
        """모터 명령으로 이동거리를 적분한다(후진은 뺀다)."""
        base = self.cfg["follow"]["base_speed"]
        du = ((left + right) / 2.0) / base * dt
        self.u += du
        self.odo += self.speed_mm_s * du
        self.last_cmd = (left, right)

    # ---------- 갈림길 기록 ----------
    def _emit_split(self, seen_side):
        kc = self.cfg["junction"]["confirm_frames"]
        side = seen_side or self.choice
        when = self.split_onset or self._ago(kc)
        if self.split_as_tee:
            # 아는 막다른 길을 지나감: 갈림길이 아니라 스퍼로 기록
            ev = self._ev("tee", when, self.ctrl_ahead, side=self.split_as_tee, known_dead=True)
            self.split_as_tee = None
        else:
            if self.route_observations is not None:
                # A dead-end recovery can emit a split before reacquiring one line.
                self.route_observations.split(self.choice, seen_side, self.junc.state == "one")
            ev = self._ev("split", when, self.ctrl_ahead, choice=side, cmd=self.choice,
                          onset=self.junc.last_onset)
            if self.decision is not None and self.decision["kind"] == "split" and self.decision["seq"] is None:
                self.decision["side"] = side
                ev["decision"] = self.decision
        self._emit(ev)

    # ---------- 막다른 길 ----------
    def _dead_end_seen(self, an, dt):
        """고른 갈림길에서 window_mm 안인데 선이 끝나 보이면 True."""
        if (self.v_plan or {}).get("kind") == "spur_in":
            return False
        d = self.decision
        if d is None or (self.odo + self.ctrl_ahead) - d["pos"] > self.rc["window_mm"]:
            self._end_n = 0
            return False
        rows = an.raw
        far_empty = all(len(rows[i]) == 0 for i in range(an.ctrl_idx + 1))
        near = [r for i in range(an.ctrl_idx + 1, len(rows)) for r in rows[i]]
        # 선이 화면 옆으로 나가며 사라지면(급커브) 선 끝이 아니다: 라인 찾기 회전이 맡는다
        sideways = self.follow.edge_side(an.w) is not None
        ended = far_empty and len(near) > 0 and not sideways
        empty = all(len(r) == 0 for r in rows)
        # 선 끝이 아래쪽 줄을 다 지나 화면에서 사라져도, 끝이 지나가는 중이었으면 이어서 센다
        ended = ended or (empty and self._end_n > 0 and not self._end_lost)
        lost = empty and self.lost_s + dt >= 0.3 and not sideways
        if ended or lost:
            if self._end_n == 0:
                self._end_odo = self.odo       # 선 끝이 조향 줄을 처음 지난 순간(확정은 몇 프레임 뒤)
                self._end_lost = lost and not ended   # 끝이 지나가는 모습 없이 통째로 놓침
            self._end_n += 1
        else:
            self._end_n = 0
            self._end_lost = False
        return self._end_n >= self.rc["end_frames"] or lost

    def _start_recover(self):
        d = self.decision
        # 아직 기록 안 된 갈림길이 있으면 먼저 기록(가지가 화면에서 빠지기 전에 선이 끝난 경우)
        if (self.junc.state == "two" and self.junc.in_split and self.crossing is None
                and self._passing_tee is None):
            self._emit_split(None)
        self._passing_tee = None
        self.junc.reset()
        self.choice = None
        self.crossing = None
        self.split_onset = None
        self._flush_pending()
        target = getattr(self.ex, "spur_target", None)
        res = target() if target is not None and self.mode != "passive" else None
        if res:
            # A mapped spur must have crossed the control row on the
            # tracked stem. Generic dead-end recovery has no such evidence.
            self._reject_dock("unverified_end")
            return
        end_pos = self.odo + self.ctrl_ahead
        ev = self._ev("dead_end", (self.t, self.odo), self.ctrl_ahead, side=d["side"],
                      ref_seq=d.get("seq"), ref_kind=d["kind"],
                      spur_mm=round(end_pos - d["pos"], 1))
        self._dispatch(ev)
        self.decision = None
        self._end_n = 0
        self.state = "reverse"
        self._rev = {"target": d["pos"] - self.rc["back_extra_mm"], "side": d["side"], "t": 0.0,
                     "limit_s": 3.0 + 2.5 * (end_pos - d["pos"] + 200) / max(self.speed_mm_s, 1.0)}
        self.follow.prev_err = 0.0
        self.log.log("note", self._odo(), msg="recover_reverse", target=round(self._rev["target"], 1))

    def _line_at(self, an, i, ref):
        lw = self.junc.lw
        from .linecam import _line_x
        cand = [_line_x(r, ref, lw) for r in an.raw[i]]
        return min(cand, key=lambda v: abs(v - ref)) if cand else None

    def _step_reverse(self, an, dt):
        """선 기울기로 방향을 잡으며 후진한다. 앞을 보며 뒤로 가므로 위치 오차보다 방향을 맞춘다."""
        r = self._rev
        r["t"] += dt
        self.t += dt
        ref = self.follow.last_x if self.follow.last_x is not None else an.w / 2.0
        x0 = self._line_at(an, an.ctrl_idx, ref)
        turn = 0.0
        if x0 is not None:
            self.follow.last_x = x0
            self.follow.missed = 0
            k = 3
            x1 = self._line_at(an, max(0, an.ctrl_idx - k), x0)
            e = (x0 - an.w / 2.0) / (an.w / 2.0)
            slope = (x1 - x0) / float(k) if x1 is not None else 0.0
            turn = -self.rc["k_slope"] * slope + self.rc["k_offset"] * e
        v = self.rc["reverse_speed"]
        left, right = -v + turn, -v - turn
        self._integrate(left, right, dt)
        if self.odo <= r["target"]:
            self._start_exit_pivot(r["side"], r.get("kind", "recover"))
            return 0.0, 0.0
        if r["t"] > r["limit_s"]:
            self._finish("recover_failed_reverse")
            return 0.0, 0.0
        return left, right

    def _start_exit_pivot(self, entry_side, kind):
        self.state = "pivot"
        side, prefer = OPP[entry_side], None
        if kind == "spur_out":
            ask = getattr(self.ex, "spur_exit_side", None)
            got = ask() if ask is not None else None
            if isinstance(got, tuple):
                side, prefer = got[0] or side, got[1]
            elif got:
                side = got
        self._piv = {"t": 0.0, "away": False, "n": 0, "side": side, "kind": kind, "prefer": prefer}
        self.log.log("note", self._odo(), msg=kind + "_pivot", dir=side)

    def _reject_turn(self, an, detail):
        # Report lateral error separately from image skew. Neither is a
        # measurement of the vehicle's physical heading.
        pose = docking.turn_pose(an, self.rc, self._floor)
        return self._reject_dock(
            detail, stage="spur_in_pivot", elapsed_s=round(self._piv["t"], 3),
            offset_px=round(pose.x-.5*an.w, 2) if pose else None,
            skew_px=round(pose.far-pose.x, 2) if pose else None,
            aligned=bool(pose and pose.aligned))

    def _shelf_turn(self, an, dt, best):
        p = self._piv
        if not self._fresh_dock_frame(dt):
            return self._reject_dock("stale_frame")
        deadline = self.rc["pivot_timeout_s"]
        extra = self.rc.get("dock_track_s", 0.)
        if p.get("axle") and extra > 0.:
            if "return_track" not in p:
                p["return_track"] = tee_approach.ReturnTrack()
            track = p["return_track"]
            if not track.allow(an, p, dt, deadline, extra):
                interrupted = p.get("tracking") and p["t"] < track.limit(deadline, extra)
                return self._reject_turn(an, "turn_track_interrupted" if interrupted else "pivot_timeout")
            if p["t"] >= deadline and not p.get("tracking"):
                p["tracking"] = True
                self.log.log("note", self._odo(), msg="dock_line_tracking", side=p["side"])
        elif p["t"] >= deadline:
            return self._reject_turn(an, "pivot_timeout")
        speed = self.rc["pivot_speed"]
        if p["away"]:
            sign = 1 if p["side"] == "left" else -1
            if (self.decision or {}).get("at_turn") and self._floor is None and not p["n"]:
                # A tee stop requires the turn, not lateral centering for a
                # subsequent straight drive. Observe the tip *during* the turn.
                if not an.raw_all[an.ctrl_idx]:
                    p["clear_s"] = p.get("clear_s", 0.) + dt
                elif p.get("clear_s", 0.) < .10:
                    p["clear_s"] = 0.
                if p.get("clear_s", 0.) >= .10:
                    prior = p.get("heading")
                    p["heading"] = tip = docking.turn_heading(an, p["side"], self.rc)
                    if (prior and tip and .003*an.w <= sign*(tip.x-prior.x) <= .06*an.w
                            and abs(tip.width-prior.width) <= .15*prior.width):
                        self._rejoin(an, tip.x)
                        if self.state == "park":
                            self._park["still"] = 0.
                        return 0., 0.
            pose = docking.turn_pose(an, self.rc, self._floor)
            previous = p.get("x")
            p["x"] = best
            if pose and pose.aligned:
                # Do not consistently stop at the near edge of the
                # acceptance band. Estimate one final bounded correction
                # from the observed motion, then require a fresh pose.
                if (self._floor is None and p.get("braking") and not p["n"]
                        and previous is not None and not p.get("trimmed")):
                    advance = sign*(pose.x-previous)
                    remaining = sign*(an.w*.5-pose.far)
                    if (.005*an.w < advance < .09*an.w
                            and remaining > max(.005*an.w, advance/3.)):
                        p["trimmed"] = True
                        trim = p["slow"]*max(2./3., min(1., remaining/advance))
                        return -sign*trim, sign*trim
                if not p["n"]:
                    p["anchor"] = pose
                    p["still"] = 0.
                else:
                    anchor = p["anchor"]
                    if (max(abs(pose.x-anchor.x), abs(pose.far-anchor.far)) > .012*an.w
                            or abs(pose.width-anchor.width) > .25*anchor.width):
                        return self._reject_turn(an, "turn_unstable")
                    p["still"] += dt
                p["n"] += 1
                p["braking"] = True
                if p["n"] >= 3 and p["still"] >= self.rc["dock_settle_s"]:
                    self._rejoin(an, pose.x)
                return 0., 0.
            if p["n"] or p.get("trimmed"):
                return self._reject_turn(an, "turn_alignment_lost")
            if best is not None and -.18 <= sign*(best/an.w-.5) <= 0.:
                track = p.get("return_track")
                if not p.get("braking") and track and track.outside_return(an, p["side"]):
                    # Slow immediately, but don't latch onto a short shadow
                    # while the actual incoming tape is still at the edge.
                    p["provisional"] = True
                else:
                    p["braking"] = True
            elif p.get("provisional") and not p.get("braking"):
                track = p["return_track"]
                if (best is not None and sign*(best/an.w-.5) < -.18
                        and track.last and track.last[1] <= .35):
                    p["provisional"] = False
            if p.get("braking") or p.get("provisional"):
                # This is the first return of the shelf arm. Do not seek
                # a later line if it leaves the acceptance zone unverified.
                if best is None or sign*(best/an.w-.5) > .11:
                    return self._reject_turn(an, "turn_past_arm")
                speed = min(speed, max(self.stall.c["min_cmd"], speed*.65))
                p["slow"] = speed
        axle = p.get("axle")
        if axle and axle.arc > 0. and not p.get("braking"):
            # Move the instantaneous centre towards the inner track. Limit
            # the outer command and keep the inner track above breakaway.
            mm = self.speed_mm_s*dt/self.cfg["follow"]["base_speed"]
            bias = min(max(0., (speed-self.stall.c["min_cmd"])*.5),
                       axle.arc/(mm*axle.ratio))
            axle.arc -= bias*mm*axle.ratio
            if bias > 0.:
                inner = 2.*bias-speed
                cmd = (inner, speed) if p["side"] == "left" else (speed, inner)
                self._integrate(cmd[0], cmd[1], dt)
                return cmd
        if p["side"] == "right":
            return speed, -speed
        return -speed, speed

    def _step_pivot(self, an, dt):
        """스퍼 반대쪽으로 제자리 회전: 스퍼 선이 가운데를 벗어난 뒤, 다른 선이 가운데에 오면 끝."""
        p = self._piv
        departure = getattr(self.ex, "departure", None) if p.get("kind") == "spur_out" else None
        if departure is not None:
            fault = departure.pivot_fault(self.ex, p["side"], dt)
            if fault:
                self._finish(fault)
                return 0.0, 0.0
        p["t"] += dt
        self.t += dt
        if p.get("timed_s"):
            if not self._fresh_dock_frame(dt):
                return self._reject_dock("stale_frame")
            goal = self.ex.spur_target()
            if not goal or goal.get("node") != (self.decision or {}).get("at_turn"):
                return self._reject_dock("goal_changed")
            if p["timed_started"]:
                if self.stall.stalled:
                    return self._reject_dock("timed_turn_stalled")
                p["timed_elapsed"] += dt
            if p["t"] >= self.rc["pivot_timeout_s"]:
                return self._reject_dock("pivot_timeout")
            if p["timed_elapsed"] >= p["timed_s"]:
                self.log.log("note", self._odo(), msg="timed_turn_elapsed", side=p["side"],
                             elapsed_s=round(p["timed_elapsed"], 3), target_s=p["timed_s"])
                self._rejoin(an, an.w*.5)
                return 0., 0.
            p["timed_started"] = True
            w = self.rc["pivot_speed"]
            return (w, -w) if p["side"] == "right" else (-w, w)
        segs = [_c for _c in an.rows[an.ctrl_idx][1]]
        c = an.w / 2.0
        best = min(segs, key=lambda v: abs(v - c)) if segs else None
        e = None if best is None else abs(best - c) / c
        if p.get("kind") == "uturn" and not p.get("empty"):
            # 유턴: 선이 화면에서 다 사라지는 순간(옆을 보는 중)을 거쳐야 뒤쪽 선을 받는다
            if p["t"] > 0.3 and all(len(r) == 0 for r in an.raw):
                p["empty"] = True
                p["away"] = True
            e = None
        if not p["away"]:
            if p["t"] > 0.3 and (e is None or e > 0.35):
                p["away"] = True
        if p.get("kind") == "spur_in":
            return self._shelf_turn(an, dt, best)
        # Inward departure measures a tape width before crossing the bar.
        # Backing out of a parked spur starts with different geometry and
        # can face a fork immediately, so keep its own rejoin policy.
        if p["away"] and departure is not None:
            if p["t"] > self.rc["pivot_timeout_s"]:
                self._finish("recover_failed_pivot")
                return 0.0, 0.0
            best = mainline_at_exit(an, departure.width)
            e = None if best is None else abs(best - c) / c
            prev = p.get("exit_x")
            if prev is not None and best is not None and abs(best-prev) > c*self.rc["pivot_center"]:
                p["n"] = 0
            p["exit_x"] = best
        if p["away"] and e is not None and e < self.rc["pivot_center"]:
            p["n"] += 1
            if p["n"] >= 2:
                self._rejoin(an, best)
                return 0.0, 0.0
        else:
            p["n"] = 0
        if p["t"] > self.rc["pivot_timeout_s"]:
            self._finish("recover_failed_pivot")
            return 0.0, 0.0
        w = self.rc["pivot_speed"]
        if p["side"] == "right":
            return w, -w
        return -w, w

    def _reset_tracking(self):
        """제자리 회전 뒤 라인을 다시 잡았을 때: 회전 중 본 모양으로 갈림길·스퍼를 잘못 내지 않게 판정 상태를 비운다."""
        self._passing_tee = None
        self.follow.reset_corner()
        self.follow.prev_err = None
        self.junc.reset()
        self.tee.armed = False
        self.tee._off = 0
        self.suppress_until = self.odo + self.rc["suppress_mm"]

    def _rejoin(self, an, x):
        self._passing_tee = None
        self.state = "follow"
        self.follow.reset_corner()
        self.follow.last_x = float(x)
        self.follow.missed = 0
        self.follow.prev_err = 0.0
        self.junc.reset()
        self.tee.armed = False
        self.tee._off = 0
        fr = an.patch_fracs
        best = max(fr, key=fr.get) if fr else None
        visible = best is not None and fr[best] >= self.cfg["patch"]["off_frac"]
        # After a U-turn only a visit accepted before the turn is a repeat.
        # A different patch in view must still pass the normal frame vote.
        if self._piv.get("kind") == "uturn":
            self.patch.seed(self.patch.active)
        else:
            self.patch.seed(best if visible else self.patch.active)
        self.suppress_until = self.odo + self.rc["suppress_mm"]
        self.lost_s = 0.0
        self.search_side = None
        kind = self._piv.get("kind", "recover")
        if kind == "spur_in" and (self.decision or {}).get("at_turn"):
            res = self.ex.spur_target()
            if not res or res["node"] != self.decision["at_turn"]:
                return self._reject_dock("goal_changed")
            self.state = "park"
            self._park = {"target": self.odo, "j": self.odo, "side": self._piv["side"],
                          "res": res, "t": 0., "at_turn": True}
            self.last_cmd = (0., 0.)
            self.decision = self._dock = None
        elif kind == "spur_in":
            if self._piv.get("axle"):
                # Do not count the extended main-line approach as travel
                # into the shelf, including on the return trip.
                self.decision["pos"] = self.odo
            self._dock = docking.EndTrack()
            self._dock.update(an, self.odo)
        self.choice = None
        self.split_onset = None
        if kind == "uturn":
            # A pre-turn spur decision cannot describe a post-turn junction.
            self.split_as_tee = None
        if self._piv.get("prefer") in ("left", "right"):
            # 회전 직후 바로 앞 갈림길: 이미 갈라져 보여 판정을 못 하니 그 가지를 고른 채로 따라간다
            self.choice = self._piv["prefer"]
            self.choice_t = self.t
        if kind in ("uturn", "spur_out"):
            self.decision = None
        self.log.log("note", self._odo(), msg=kind + "_done")
        if self.route_observations is not None:
            self.route_observations.turn(kind, self._piv["side"])
        if kind in ("spur_out", "uturn"):
            hook = getattr(self.ex, "spur_exited" if kind == "spur_out" else "uturned", None)
            if hook is not None:
                hook(self.odo)
            self._poll_policy()

    def _is_crossing(self, pend, ons):
        """보류 중인 merge 뒤 1->2가 X자 교차인지 판단한다.

        교차면 두 선이 자리를 바꾼다: 다른 선은 내가 있던 쪽으로 빠지고 기울기(방향)를 유지한다.
        둘 중 하나면 교차로 본다.
        (1) 내가 있던 쪽으로 빠지는 조각이 더 비스듬하다(곧은 선을 탄 채 다른 선이 가로지름)
        (2) 그쪽 조각 기울기가 merge 직전 다른 선 기울기와 이어진다(내 선이 휘어 있어 (1)이 안 맞을 때)
        둘 다 아니면(합류 뒤 같은 쪽으로 다시 갈라짐 - 보라 패치 뒤 렌즈 등) 보통 갈림길이다."""
        mine = pend.get("side")
        if mine not in OPP:
            return False
        if ons.get("slanted") == mine:
            return True
        sl = ons.get("slopes") or [None, None]
        new = {"left": sl[0], "right": sl[1]}
        ps = pend.get("slopes")
        if ps and new[mine] is not None:
            # 교차면 다른 선이 방향을 유지한 채 내가 있던 쪽으로 넘어온다: 그쪽 조각 기울기가
            # merge 전 다른 선 기울기와 비슷하고, 내 선 기울기보다 그쪽에 더 가까워야 한다.
            sm, so = ps
            d_other = abs(new[mine] - so)
            d_mine = abs(new[mine] - sm)
            ons["cross_fit"] = [round(d_other, 1), round(d_mine, 1)]
            return d_other < d_mine and d_other <= max(3.0, 0.5 * abs(so - sm))
        return False

    def _window(self):
        """교차 판정 거리 창(mm). passive에서는 명목 속도로 늘린 내부 거리로 비교한다."""
        return float(self.cfg["junction"].get("cross_window_mm", 300))

    def stop(self, reason="user_stop"):
        self._finish(reason)
