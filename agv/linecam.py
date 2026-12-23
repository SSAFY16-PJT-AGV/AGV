# -*- coding: utf-8 -*-
"""카메라 한 프레임에서 라인·색 패치·갈림길을 찾고, 라인을 따라가는 조향값을 낸다.

전제: 카메라가 차체 앞 바닥을 비스듬히 내려다본다(화면 아래 = 가까움, 위 = 멂).
좌표는 화면 픽셀 기준이다. 버드아이뷰·캘리브레이션 없이 동작하도록 만들었다.

- 라인: HSV에서 어둡고(V 낮음) 채도 낮은(S 낮음) 픽셀. 색 패치 위에 인쇄된 검은 선도 잡힌다.
- 갈림길: 같은 두 선의 전방 모양과 시간에 따른 간격 변화를 함께 추적한다.
  주행 중 공통 줄기가 안 보이면 조향 줄과 전방 양쪽에서 벌어지는지 확인한다.
  짧은 분기(갈라짐과 합쳐짐이 한 화면에 다 보이는 경우)도 순서대로 두 이벤트가 나온다.
  1 -> 2가 될 때마다 두 조각을 위쪽 줄로 따라가 어느 쪽이 비스듬한지(slanted) 기록한다.
  X자 교차는 "merge 직후, merge 때 다른 선이 들어온 쪽의 반대편으로 비스듬한 선이 갈라짐"이라
  runner가 이 정보로 교차와 진짜 갈림길을 구분한다.
- 스퍼(T자): 조향 줄에서 라인 조각이 한쪽으로만 아주 넓어지면(옆으로 뻗은 선이 지나가는 중)
  그쪽에 스퍼가 있다고 본다(TeeTracker). 라인 추종은 넓은 조각의 내 선 쪽 가장자리를 쓴다.
- 급한 가지(V자): 모서리 곡선 위에서 급하게 꺾여 나가는 가지는 조향 줄에서 갈라지는 모습이
  보이지 않고, 옆에서 들어와 내 선과 만나는 선(합류와 같은 모양)으로 보인다. 매끄러운 합류는
  접선으로 붙어서 간격이 천천히 준다. 옆에서 가파르게 들어와 vee_max_frames 안에 붙었는데,
  붙은 뒤 내 선이 그 선 쪽으로 휘어 나가면 "vee"(그쪽에 급한 가지), 반대쪽으로 휘면 옆에서 붙는
  T자 합류라서 무시한다. "vee"가 나는 순간 그 만나는 점(J)이 조향 줄에 있다.
- 색 패치: 화면 아래쪽 영역에서 색 비율이 임계값을 넘으면 진입 이벤트.

Python 3.6 + numpy + OpenCV(Jetson 기본 이미지).
"""
import copy
import math
from collections import namedtuple

import cv2
import numpy as np

from .continuity import LineMemory
from . import tee_geometry

DEFAULT_CONFIG = {
    "frame": {"width": 320, "height": 240, "flip": 0},
    "line": {
        "v_auto": True,         # 프레임마다 테이프·매트 밝기를 재서 그 사이에 문턱을 둔다. 조명이 바뀌어도 따라간다
                                # (실물: 어두운 방 매트 108·테이프 20, 밝은 곳 매트 210·테이프 90). false면 v_max·v_dark 고정값
        "v_split": 0.25,        # 문턱 = 테이프 밝기 + 이 비율 x (매트 - 테이프)
        "v_dark_split": 0.13,   # 채도와 상관없이 라인으로 볼 밝기도 같은 식
        "v_max": 80,            # (v_rel이 null일 때) 이보다 어두우면 라인 후보
        "s_max": 90,            # 이보다 채도가 높으면 색 패치로 보고 제외
        "v_dark": 55,           # (v_rel이 null일 때) 이보다 어두우면 채도와 상관없이 라인(어두운 픽셀은 S가 노이즈로 튐)
        "blur": 5,              # 가우시안 블러 커널(0이면 끔)
        "roi_top": 0.30,        # 스캔 영역(화면 높이 비율)
        "roi_bottom": 0.96,
        "rows": 14,             # 스캔 줄 수
        "control_row": 0.80,    # 조향에 쓰는 줄 위치
        "min_w_frac": 0.02,     # 라인 조각 최소/최대 폭(화면 폭 비율)
        "max_w_frac": 0.60,
        "gap_close_px": 4,      # 이보다 좁은 끊김은 이어 붙임
        "border_drop_frac": 0.6,  # 화면 왼/오른쪽 끝에 붙은 어두운 조각이 스캔 줄의 이 비율 이상에 있고 그 줄들에
                                  # 다른 라인 조각도 보이면 매트 밖 바닥으로 보고 뺀다(0이면 끔)
    },
    "junction": {
        "confirm_frames": 3,    # 조각 수 변화가 이만큼 이어져야 인정
        "join_k": 1.7,          # 두 조각 중심 간격 < join_k x 라인폭 이면 "붙어 있음"(합류 판정)
        "split_max_k": 2.6,     # 공통 줄기를 못 볼 때만 분기 후보와 옆 선의 첫 간격을 구분
        "split_trend_px": 1.0,  # 확인 프레임 동안 간격이 이만큼 이상 벌어져야 split
        "merge_conv_k": 3.2,    # 빠르게 좁혀지던 두 조각은 간격이 이 배수 안이면 합류로 본다(가파른 교차용)
        "slant_rows": 4,        # 1->2 순간 각 조각을 위로 따라가 기울기를 잴 줄 수
        "slant_min_px": 3.0,    # 줄당 x 변화 차이가 이보다 작으면 어느 쪽이 비스듬한지 모름
        "fork_frames": 2,       # 앞쪽 갈래 모양이 이만큼 이어지면 fork_ahead
        "fork_gap_k": 3.0,      # 갈래 모양의 위쪽 두 조각 간격 상한(라인폭 배수)
        "cross_window_mm": 300, # merge 후 이 거리 안에서 반대편으로 갈라지면 X자 교차
        "vee_max_frames": 5,    # 옆에서 들어온 선이 이 프레임 수 안에 붙으면 급한 가지(V자)
        "vee_cont_px": 4.0,     # 그리고 붙은 뒤 내 선이 그 선 쪽으로 이만큼(줄당 px) 휘어 나가야 V자
    },
    "tee": {
        "width_k": 3.0,         # 조향 줄 조각 폭이 라인폭의 이 배수보다 넓고
        "ext_k": 1.8,           # 한쪽으로 라인폭의 이 배수 이상 뻗고
        "other_k": 1.0,         # 반대쪽은 이 배수 이하일 때 스퍼
        "confirm_frames": 2,
        "rearm_frames": 4,
        "clear_rows": 3,        # 조향 줄에서 이만큼 위·아래 줄은 보통 폭 선 하나여야 함(스퍼 띠는 얇다)
        # 느슨 기준(확인 프레임 이어 세기에만): 이 배수(라인폭)보다 좁은 틈으로 끊긴 조각은 잇고, 위·아래 확인 줄은
        # loose_clear_need개만 보통 폭이면 됨. 0이면 끔. 자세한 건 TeeDetector.update
        "join_gap_k": 0.6,
        "loose_clear_need": 1,
    },
    "geom": {
        # 차체 회전 중심에서 각 판정 지점까지 바닥 거리(mm). 이벤트 위치(odo_mm)를 실제 지점으로 맞춘다.
        # ctrl_ahead_mm: camtool snap의 debug.png 파란 가로줄(조향 줄)이 바닥에서 차체 앞 몇 mm인지 잰 값
        # patch_ahead_mm: 패치 진입 이벤트가 날 때 패치 앞 가장자리까지 거리(대략 조향 줄과 비슷)
        "ctrl_ahead_mm": 116,
        "patch_ahead_mm": 125,
    },
    "speedcal": {
        # 패치가 화면 가로줄을 지나가는 동안(앞 가장자리~뒤 가장자리) 모터 명령 적분이 얼마였는지로
        # "명령 1당 실제 mm"를 다시 잰다. patch.length_mm가 있어야 동작한다. agv/speedcal.py 참고
        "rows": 10, "row_top": 0.32, "row_bottom": 0.95,   # 재는 가로줄(화면 높이 비율)
        "on": 0.10, "off": 0.05, "end_frames": 2,          # 패치가 보이기 시작/끝 판정(줄의 색 비율)
        "min_peak": 0.15,       # 줄마다 패치가 이 비율 이상 덮어야 그 줄을 씀
        "min_rows": 4,          # 쓸 수 있는 줄이 이만큼 있어야 한 번의 측정으로 침
        "max_spread": 0.08,     # 줄마다 잰 값의 사분위 폭 / 중앙값이 이보다 크면 버림
        "turn_max": 0.20,       # 지나는 동안 |좌-우|/(좌+우) 평균이 이보다 크면(곡선) 버림
        "alpha": 0.4,           # 새 측정을 섞는 비율(첫 측정은 그대로 씀)
        "max_jump": 0.35,       # 지금 값과 이 비율 넘게 다르면 이상치로 버림
        "max_frames": 300,
    },
    "patch": {
        "region_top": 0.55,     # 패치 판정 영역(화면 아래쪽)
        "length_mm": None,      # 패치의 진행 방향 길이(전부 같은 크기). 넣으면 지날 때마다 속도를 보정(speedcal)
        "length_mm_by_color": {},  # 길이가 다른 패치만 색별로(예: {"pink": 149, "skyblue": 149}). 없는 색은 length_mm
        "s_min": 90, "v_min": 50,
        "on_frac": 0.20, "off_frac": 0.06,
        "on_frames": 3, "off_frames": 5,
        # OpenCV HSV의 H 범위(0~180). 실제 조명에서 tools/autocolor.py로 잡을 것.
        # 새 매트(ssafy_v3)에 충전 패치 색 둘(분홍, 하늘)이 늘어 파랑·보라 범위를 나눴다.
        # 하늘-파랑, 분홍-보라·빨강은 H가 가까워 실물에서 꼭 autocolor로 다시 잡는다.
        "colors": {
            "red": [[0, 6], [170, 180]],
            "orange": [[7, 18]],
            "yellow": [[19, 38]],
            "green": [[40, 90]],
            "skyblue": [[91, 102]],
            "blue": [[103, 124]],
            "purple": [[125, 154]],
            "pink": [[155, 169]],
        },
    },
    "follow": {
        "base_speed": 0.30,     # jetbot Robot.set_motors 단위(-1~1)
        "kp": 0.35, "kd": 0.04,
        "slow_k": 0.5,          # 오차가 크면 감속
        "max_cmd": 0.6,
        "lost_timeout_s": 1.0,  # 라인을 이만큼 못 보면 정지
        "jump_frac": 0.3,       # 화면 옆 끝에 붙은 조각이 마지막 라인 위치에서 화면 폭의 이 비율보다 멀면
                                # 라인이 아니라 매트 밖 바닥·그림자로 보고 무시
        "max_jump_frac": 0.5,   # 옆 끝에 안 붙은 조각도 이 비율보다 멀면 무시(먼 줄에 보이는 매트 밖 바닥)
        "edge_frac": 0.3,       # 화면 가장자리에서 연속해서 바깥쪽으로 나가는 선을 확인한 뒤에만 회전 탐색
        "search_timeout_s": 4.0,  # 그렇게 찾는 최대 시간(그 뒤 정지)
        "min_track": 0.0,       # 라인을 따라갈 때 안쪽 궤도 명령의 하한(0이면 끔). 0.2쯤 주면 양쪽이 같이 밀며 크게 돈다
        "track_jump_frac": 0.2,   # 바로 앞 프레임에 라인을 봤으면, 화면 폭의 이 비율보다 먼 조각으로는 안 넘어감
        "min_w_k": 0.3,           # 라인 폭(조향 줄)의 이 배보다 가는 조각은 라인이 아님(패치 가장자리의 가는 어두운 띠 등)
    },
}


def merge_config(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge_config(out[k], v)
        else:
            out[k] = v
    return out


def _runs(row_bool, close_px):
    """1차원 bool 배열에서 True 구간 [(x0, x1)] (x1 포함)."""
    r = row_bool.astype(np.int8)
    d = np.diff(np.concatenate(([0], r, [0])))
    starts = np.where(d == 1)[0]
    ends = np.where(d == -1)[0] - 1
    runs = []
    for s, e in zip(starts, ends):
        if runs and s - runs[-1][1] - 1 <= close_px:
            runs[-1] = (runs[-1][0], int(e))
        else:
            runs.append((int(s), int(e)))
    return runs


class Analysis(object):
    """한 프레임 분석 결과."""

    def __init__(self):
        self.w = self.h = 0
        self.rows = []          # [(y, [xc, ...]), ...] 위(먼 곳)부터
        self.widths = []        # rows와 같은 순서의 조각 폭 [[w, ...], ...]
        self.raw = []           # rows와 같은 순서, 폭 필터 전 조각 [(x0, x1), ...] (스퍼 판정용)
        self.raw_all = []       # raw와 같되 매트 밖 바닥으로 뺀 조각도 남김(라인 추종용: 바닥에 붙은 선도 따라감)
        self.ctrl_idx = 0
        self.patch_fracs = {}
        self.patch_roi = None
        self.hsv = None         # 재변환 없이 패치 위쪽 본선도 검사한다.
        self.line_mask = None
        self.sat_rows = []      # 속도 보정용: 정해진 가로줄마다 채도 높은(패치) 픽셀 비율
        self.dropped_sides = set()  # 매트 밖 바닥으로 보고 뺀 화면 쪽(left/right)
        self.mat_v = None           # 이 프레임의 매트 밝기 추정
        self.v_max = None           # 이 프레임에 쓴 라인 밝기 문턱
        self.v_dark = None
        self.line_v = None
        self.stem = None        # 양쪽 대비와 세로 연결이 확인된 조향 전용 선. 갈래 개수에는 넣지 않는다.
        self.branch = None      # (requested side, observed x or None) on a confirmed fork


def line_thresholds(v, lc):
    """매트(70백분위)와 테이프(3백분위)로 저채도 선과 유색 영역의 밝기 상한을 정한다."""
    if not lc.get("v_auto"):
        return lc["v_max"], lc["v_dark"], None, None
    h = v.shape[0]
    sub = v[int(lc["roi_top"] * h):int(lc["roi_bottom"] * h):2, ::2]
    line_v, mat_v = [float(x) for x in np.percentile(sub, [3, 70])]
    k, kd = lc.get("v_split", 0.25), lc.get("v_dark_split", 0.13)
    gap = mat_v - line_v
    if gap < 0.40 * mat_v:
        # Blend the neutral-tape cutoff from its value at 40% contrast to
        # the blank-floor limit at 25%. Never widen the saturated-colour
        # exception or supply a weak tape estimate to fork/tee detection.
        t = max(0., (gap / mat_v - 0.25) / 0.15)
        weight = t * t * t * (10. - 15. * t + 6. * t * t)
        limit = 0.35 + weight * (0.60 + 0.40 * k - 0.35)
        return limit * mat_v, 0.2 * mat_v, mat_v, None
    return line_v + k * gap, line_v + kd * gap, mat_v, line_v


def _weak_tape(mask, v, mat_v, ys, ctrl, min_width, gap):
    """Keep the original dark mask plus at most one long interior stripe."""
    top, bottom = int(ys[0]), int(ys[-1]) + 1
    y = int(ys[ctrl]) - top
    # Do not turn a good steering observation into two branches.
    strong = mask & (v < .35 * mat_v)
    if any(b-a+1 >= min_width for a, b in _runs(strong[ys[ctrl]], gap)):
        return strong
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask[top:bottom])
    candidates = []
    for label, (x, start, width, height, area) in enumerate(stats[1:], 1):
        if (x > 0 and x + width < mask.shape[1] and start <= y < start + height
                and height >= max(1.5 * width, 3 * (bottom-top) / len(ys))
                and area >= min_width * height
                and np.count_nonzero(labels[y] == label) >= min_width):
            candidates.append(label)
    if len(candidates) == 1:
        strong[top:bottom] |= labels == candidates[0]
    return strong


def _offmat_sides(per_row, w, frac):
    """매트 가장자리 밖 바닥이 화면 옆에 보이는지. 그 쪽 끝에 붙은 어두운 조각이 스캔 줄의 frac 이상에 있고,
    그 줄들의 절반 이상에 끝에 안 붙은 조각(진짜 라인)도 같이 보이면 그 쪽을 뺀다.
    라인이 급히 휘어 화면 옆으로 나갈 때는 다른 조각이 없으므로 빼지 않는다. 반환: {"left", "right"} 부분집합."""
    out = set()
    if not frac or not per_row:
        return out
    for side in ("left", "right"):
        touch = 0
        with_other = 0
        for runs in per_row:
            at = [r for r in runs if (r[0] <= 1 if side == "left" else r[1] >= w - 2)]
            if at:
                touch += 1
                if len(runs) > len(at):
                    with_other += 1
        if touch >= frac * len(per_row) and with_other >= 0.5 * touch:
            out.add(side)
    return out


def _patch_stripes(hsv, ys, runs, lc, pc):
    """Recover only a missing row between coloured shoulders, never an extra fork."""
    w = hsv.shape[1]
    low, high = lc["min_w_frac"] * w, lc["max_w_frac"] * w
    strips = []
    for y in ys:
        row = hsv[y]
        neutral = row[:, 1] < min(lc["s_max"], pc["s_min"])
        candidates = []
        for a, b in _runs(neutral, 0):
            width = b - a + 1
            if not low <= width <= high:
                continue
            # Measure both flanks at the scale of this stripe. A mat edge,
            # a specular spot or a coloured shadow does not qualify.
            half = width // 2
            if not half or a < half or b + half >= w:
                continue
            left = row[a-half:a]
            right = row[b+1:b+1+half]
            middle = row[a:b+1, 2]
            if all(np.count_nonzero((side[:, 1] >= pc["s_min"]) &
                                    (side[:, 2] > middle.max())) > half / 2.
                   for side in (left, right)):
                candidates.append((a, b))
        strips.append(candidates)
    for i, candidates in enumerate(strips):
        if runs[i] or len(candidates) != 1:
            continue
        a, b = candidates[0]
        # Demand a connected segment on three consecutive scan rows.
        for j in range(max(i-2, 0), min(i+1, len(strips)-2)):
            if all(len(row) == 1 and row[0][0] <= b and row[0][1] >= a
                   for row in strips[j:j+3]):
                runs[i] = [(a, b)]
                break


def _local_stem(hsv, ys, lc, ctrl):
    """Find one continuous stripe under uneven light, independent of patch labels.

    Horizontal closing proposes valleys in brightness and saturation. Check
    *both* actual shoulders at the measured stripe width, so an edge of the
    mat, a one-sided shadow or a bright desaturated hole cannot supply a line.
    Keep this separate from the topology mask: a recovery isn't a new fork.
    """
    w = hsv.shape[1]
    low, high = lc["min_w_frac"] * w, lc["max_w_frac"] * w
    sv = hsv[ys, :, 1:].astype(np.float32)
    back = cv2.morphologyEx(sv, cv2.MORPH_CLOSE, np.ones((1, int(high) | 1), np.uint8))
    s, v = sv[:, :, 0], sv[:, :, 1]
    bs, bv = back[:, :, 0], back[:, :, 1]
    # On muted print a smaller luminance drop needs a second, chromatic
    # edge. On neutral material require the full original dark contrast.
    def contrast(s, v, bs, bv):
        return (v < .60 * bv) | ((s < .60 * bs) & (bs - s > .13 * lc["s_max"]))

    mask = (s < lc["s_max"]) & contrast(s, v, bs, bv)
    chain = []
    best = None
    for i, row in enumerate(mask):
        stripe = None
        for a, b in _runs(row, lc["gap_close_px"]):
            width = b - a + 1
            half = width // 2
            if not low <= width <= high or not half or a < half or b + half >= w:
                continue
            core = sv[i, a:b+1].mean(axis=0)
            sides = [side.mean(axis=0) for side in (sv[i, a-half:a], sv[i, b+1:b+1+half])]
            if not all(core[1] < side[1] and contrast(core[0], core[1], *side) for side in sides):
                continue
            if stripe is not None:  # ambiguous row, never choose between two branches
                stripe = None
                chain = []
                break
            stripe = (i, a, b)
        if stripe is None:
            continue
        # One obscured scan row may lie between two overlapping observations.
        # Do not bridge a fork, or extend a thin stripe into a transverse bar.
        _, a, b = stripe
        if chain:
            prev, l, r = chain[-1]
            overlap = min(r, b) - max(l, a) + 1
            if i-prev > 2 or 2*overlap < max(b-a+1, r-l+1):
                chain = []
        chain.append(stripe)
        if len(chain) < 3:
            continue
        # The ribbon must extend longitudinally at least its own width.
        length = ys[i] - ys[chain[0][0]] + (ys[i] - ys[i-1])
        if length < b - a + 1:
            continue
        j, left, right = min(chain, key=lambda t: abs(t[0]-ctrl))
        if best is None or abs(j-ctrl) < abs(best[0]-ctrl):
            best = (j, (left, right))
    return best


def _boundary_patch(fracs, hue, sat, colored, pc):
    """Use chromatic support to disambiguate pixels between nearby hue bands."""
    # Normally the original area vote is sufficient. When the largest group was
    # discarded, a low-saturation tail alone can otherwise fire a false stop.
    count = cv2.countNonZero(colored.view(np.uint8))
    largest = max(fracs.values(), default=0.) * colored.size
    if count < pc["on_frac"] * colored.size or 2 * largest >= count:
        return
    bands = sorted((lo, hi, name) for name, intervals in pc["colors"].items()
                   for lo, hi in intervals)
    for left, right in zip(bands, bands[1:]):
        gap = right[0] - left[1] - 1
        if gap <= 0 or left[2] == right[2]:
            continue
        if gap > min(left[1] - left[0] + 1, right[1] - right[0] + 1):
            continue
        inside = colored & (hue > left[1]) & (hue < right[0])
        missing = int(inside.sum())
        if missing <= largest:
            continue
        # When most pixels have a label and the area vote agrees with the
        # centre of the two-band distribution, keep the calibrated vote.
        # Restrict the mean to this interval (hue wraps at red).
        if 2 * missing <= count:
            centre = hue[colored & (hue >= left[0]) & (hue <= right[1])].mean()
            boundary = (left[1] + right[0]) / 2.
            if (centre - boundary) * (fracs[right[2]] - fracs[left[2]]) > 0:
                return
        strong = colored & (sat >= np.median(sat[colored]))
        votes = [int((strong & (hue >= lo) & (hue <= hi)).sum())
                 for lo, hi, _ in (left, right)]
        winner, other = (left, right) if votes[0] > votes[1] else (right, left)
        # Retain only a supported label. Never fill a gap with no evidence,
        # or let a tied vote advance the three-frame tracker.
        if max(votes) > 2 * min(votes) and fracs[winner[2]] >= pc["off_frac"]:
            fracs[winner[2]] += missing / float(colored.size)
        else:
            fracs[winner[2]] = 0.
        fracs[other[2]] = 0.
        return


def analyze(bgr, cfg):
    h, w = bgr.shape[:2]
    lc = cfg["line"]
    src = cv2.GaussianBlur(bgr, (lc["blur"], lc["blur"]), 0) if lc.get("blur") else bgr
    hsv = cv2.cvtColor(src, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    v_max, v_dark, mat_v, line_v = line_thresholds(v, lc)
    mask = ((v < v_max) & ((s < lc["s_max"]) | (v < v_dark))).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

    an = Analysis()
    an.hsv = hsv
    an.w, an.h = w, h
    an.mat_v, an.v_max, an.v_dark, an.line_v = mat_v, v_max, v_dark, line_v
    ys = np.linspace(lc["roi_top"] * h, lc["roi_bottom"] * h, lc["rows"]).astype(int)
    min_w, max_w = lc["min_w_frac"] * w, lc["max_w_frac"] * w
    an.ctrl_idx = int(np.argmin(np.abs(ys - lc["control_row"] * h)))
    if mat_v is not None and line_v is None and v_max > .35 * mat_v:
        mask = _weak_tape(mask, v, mat_v, ys, an.ctrl_idx, min_w, lc["gap_close_px"])
    an.line_mask = mask
    per_row = []
    for y in ys:
        y0, y1 = max(0, y - 1), min(h, y + 2)
        band = mask[y0:y1].mean(axis=0) > 0.5
        per_row.append([(a, b) for a, b in _runs(band, lc["gap_close_px"]) if (b - a + 1) >= min_w])
    pc = cfg["patch"]
    if (lc.get("v_auto") and not all(per_row) and
            np.count_nonzero(s[ys] >= pc["s_min"]) >= pc["on_frac"] * len(ys) * w):
        _patch_stripes(hsv, ys, per_row, lc, pc)
    drop = _offmat_sides(per_row, w, lc.get("border_drop_frac", 0.0))
    an.dropped_sides = drop
    for y, allruns in zip(ys, per_row):
        if drop:
            allruns = [(a, b) for a, b in allruns
                       if not (("left" in drop and a <= 1) or ("right" in drop and b >= w - 2))]
        runs = [(a, b) for a, b in allruns if (b - a + 1) <= max_w]
        an.rows.append((int(y), [(a + b) / 2.0 for a, b in runs]))
        an.widths.append([float(b - a + 1) for a, b in runs])
        an.raw.append(allruns)
    an.raw_all = per_row
    # A clean, connected control stripe already has priority. Only pay for
    # the local pass when there are gaps or a side bar obscures the track.
    if lc.get("v_auto") and (not all(per_row) or not an.rows[an.ctrl_idx][1]):
        an.stem = _local_stem(hsv, ys, lc, an.ctrl_idx)

    sc = cfg.get("speedcal")
    if sc:
        sat = (s >= pc["s_min"]) & (v >= pc["v_min"])
        for y in np.linspace(sc["row_top"] * h, sc["row_bottom"] * h, sc["rows"]).astype(int):
            an.sat_rows.append(float(sat[max(0, y - 1):min(h, y + 2)].mean()))
    top = int(pc["region_top"] * h)
    hh, ss, vv = hsv[top:, :, 0], hsv[top:, :, 1], hsv[top:, :, 2]
    an.patch_roi = (hh, ss, vv)
    colored = (ss >= pc["s_min"]) & (vv >= pc["v_min"])
    area = float(colored.size)
    for name, ranges in pc["colors"].items():
        m = np.zeros_like(colored)
        for lo, hi in ranges:
            m |= (hh >= lo) & (hh <= hi)
        an.patch_fracs[name] = float((m & colored).sum()) / area
    _boundary_patch(an.patch_fracs, hh, ss, colored, pc)
    return an


class PatchTracker(object):
    """색 패치 진입을 히스테리시스로 한 번만 잡는다."""

    def __init__(self, cfg):
        self.c = cfg["patch"]
        # A wide label must not extend its tolerance across a narrower one.
        self._bands = {}
        self._widths = np.full(180, 180, dtype=int)
        for name, ranges in self.c["colors"].items():
            band = np.zeros(180, dtype=bool)
            for low, high in ranges:
                band[low:high + 1] = True
            self._bands[name] = band
            self._widths[band] = np.minimum(self._widths[band], band.sum())
        self.seed(None)

    def seed(self, active):
        """Forget the previous camera footprint on exit or after a pivot."""
        self.active = active
        self.interrupt()
        self._off_n = 0
        self._footprint = self._visit_hues = None
        self._mapped_entry = False

    def interrupt(self):
        """A gap breaks entry votes without ending a confirmed visit."""
        self._muted = self._cand = None
        self._cand_n = 0

    def _visible(self, s, v):
        return (s >= .5*self.c["s_min"]) & (v >= self.c["v_min"])

    def _covers(self, sat, mask):
        # Nearly neutral surfaces carry little reliable hue information.
        weight = np.minimum(sat[mask].astype(np.float32) / max(self.c["s_min"], 1), 1.)
        return np.square(weight).sum() >= self.c["on_frac"] * mask.size

    def _print_saturation(self, s, v):
        """Estimate saturation under a common additive light component.

        A common BGR offset leaves chroma (S*V) unchanged. Use a dark,
        neutral area as a reference, never the print itself. Leave at least
        v_min at the reference and bound the adjustment to one v_min.
        Raw hue, visibility and patch fractions stay untouched.
        """
        floor = self.c["v_min"]
        dark = v[s < .5 * self.c["s_min"]]
        k = max(0, int(math.ceil(self.c["off_frac"] * v.size)) - 1)
        if dark.size <= k or floor <= 0:
            return s
        reference = int(np.partition(dark, k)[k])
        lift = min(floor, reference - floor)
        if lift <= 0:
            return s
        adjusted = s.astype(np.float32)
        ink = (v > reference) & self._visible(s, v)
        value = v[ink].astype(np.float32)
        # An almost equally bright background is not a dark reference.
        adjusted[ink] *= value / np.maximum(reference, value - lift)
        return adjusted

    def _dominant(self, core, total):
        n = np.count_nonzero(core)
        return n >= self.c["off_frac"] * core.size and 2*n > total

    @staticmethod
    def _hues(peak, width):
        distance = np.abs(np.arange(180)-peak)
        return 2*np.minimum(distance, 180-distance) <= width

    def approach_region(self, an):
        """Current print on a corroborated visit, never a cached tape mask."""
        if not self._mapped_entry or self.active is None or an.hsv is None:
            return None
        h, s, v = cv2.split(an.hsv)
        return self._visit_hues[h] & self._visible(s, v)

    def _route_region(self, an, color):
        """Grow support only around measured, calibrated colour on the mat.

        The lengthwise tape can cut a patch in two. Disconnected speckles
        cannot pool their votes, and weak pixels carry less area than a
        fully saturated pixel. Leave the measured patch fractions intact.
        """
        roi = getattr(an, "patch_roi", None)
        c = self.c
        if (roi is None or color not in self._bands or c["s_min"] <= 0
                or any(v >= c["off_frac"] for k, v in an.patch_fracs.items() if k != color)):
            return None
        h, s, v = roi
        visible = self._visible(s, v)
        same = self._bands[color][h] & visible
        if np.count_nonzero(same) < c["on_frac"]*same.size:
            return None
        _, labels, stats, _ = cv2.connectedComponentsWithStats(same.view(np.uint8))
        keep = stats[:, cv2.CC_STAT_AREA] >= c["off_frac"]*same.size
        keep[0] = False  # background
        if not 1 <= keep.sum() <= 2:
            return None
        region = keep[labels]
        # Only connected pixels can outvote other hues, including unlabelled ones.
        sat = s
        if an.patch_fracs.get(color, 0.) < c["off_frac"]:
            sat = self._print_saturation(s, v)
            if sat is s or np.count_nonzero((sat >= c["s_min"]) & visible & ~same) >= c["off_frac"]*same.size:
                return None
        strong = visible & (sat >= c["s_min"])
        core = strong & region
        if not self._dominant(core, np.count_nonzero(strong)):
            return None
        if not self._covers(s, region) or self._covers(sat, visible & ~same):
            return None
        peak = int(np.bincount(h[core], minlength=180).argmax())
        return region, peak

    def _route_entry(self, an, expected):
        prior, self._muted = self._muted, None
        if expected is None:
            return None
        color = expected[-1]
        reading = self._route_region(an, color)
        if reading is None:
            return None
        mask, peak = reading
        hues, votes = self._bands[color] & self._hues(peak, self._widths[peak]), 1
        if prior is not None and prior[0] == expected and prior[1].shape == mask.shape:
            _, old, ref, n = prior
            area = max(np.count_nonzero(old), np.count_nonzero(mask))
            if ref[peak] and 2*np.count_nonzero(mask & old) > area:
                hues, votes = ref, n+1
        if votes < self.c["on_frames"]:
            self._muted = (expected, mask, hues, votes)
            return None
        self.seed(color)
        self._mapped_entry = True
        self._visit_hues, self._footprint = hues, mask
        return color

    def _continuous(self, an):
        """Keep a visit only while its colour and spatial support agree.

        The reference hue is fixed at entry. Only the footprint moves with
        the camera, so a sequence of small changes cannot drift indefinitely.
        This never supplies a vote for a new label.
        """
        roi = getattr(an, "patch_roi", None)
        if roi is None or self.active not in self._bands:
            return False
        h, s, v = roi
        strong = (s >= self.c["s_min"]) & (v >= self.c["v_min"])
        total = np.count_nonzero(strong)
        if total < self.c["off_frac"] * strong.size:
            return False
        if self._visit_hues is None:
            if an.patch_fracs.get(self.active, 0.) < self.c["on_frac"]:
                return False
            # Calibrated band width gives the scale. Use the measured peak
            # within that band, including labels that wrap around hue zero.
            band = self._bands[self.active]
            hist = np.bincount(h[strong], minlength=180) * band
            if not hist.any():
                return False
            self._visit_hues = self._hues(hist.argmax(), np.minimum(band.sum(), self._widths))
        current = strong & self._visit_hues[h]
        if not self._dominant(current, total):
            return False
        prev = self._footprint
        if prev is None or prev.shape != current.shape:
            self._footprint = current
            return False
        overlap = np.count_nonzero(prev & current)
        if 2 * overlap <= min(np.count_nonzero(prev), np.count_nonzero(current)):
            return False
        self._footprint = current
        return True

    def _still_visible(self, an, exclusive=False):
        """Support a current visit. Weak colour cannot vote for a new one."""
        roi = getattr(an, "patch_roi", None)
        if roi is None or self.active not in self.c["colors"]:
            return False
        hue, sat, val = roi
        same = self._bands[self.active][hue] & (val >= self.c["v_min"])
        other = ~same & (val >= self.c["v_min"])
        if self._covers(sat, same):
            return not (exclusive and self._covers(sat, other))
        if self._visit_hues is None:
            return False
        # A temporary lift must not split a visit. Only the measured hue
        # neighbourhood can maintain it and other prints still veto it.
        current = same & self._visit_hues[hue] & self._visible(sat, val)
        if np.count_nonzero(current) < self.c["on_frac"] * same.size:
            return False
        adjusted = self._print_saturation(sat, val)
        return self._covers(adjusted, current) and not self._covers(adjusted, other)

    def supports_active(self, an):
        """Evidence for a known approach, never a new patch or a change of label."""
        if self.active is None:
            return False
        visible = [c for c, f in an.patch_fracs.items() if f >= self.c["on_frac"]]
        if visible:
            return visible == [self.active]
        # A seed or an unexpired exit timer alone is not a sighting. Require
        # measured entry hues, no rival colour and broad current hue support.
        return (self._visit_hues is not None
                and not any(c != self.active and f >= self.c["off_frac"]
                            for c, f in an.patch_fracs.items())
                and self._still_visible(an, exclusive=True))

    def update(self, an, expected=None):
        fr = an.patch_fracs
        best = max(fr, key=fr.get) if fr else None
        bf = fr.get(best, 0.0)
        if self._continuous(an):
            self._cand, self._cand_n, self._off_n = None, 0, 0
            return None
        event = None
        if best is not None and bf >= self.c["on_frac"] and best != self.active:
            if self._cand == best:
                self._cand_n += 1
            else:
                self._cand, self._cand_n = best, 1
            if self._cand_n >= self.c["on_frames"]:
                self.seed(best)
                self._continuous(an)
                event = best
        else:
            self._cand, self._cand_n = None, 0
        if self.active is None:
            # Strong entries win first. A change in saturation alone
            # must not split one continuous region into two visits.
            return self._route_entry(an, expected)
        if fr.get(self.active, 0.) < self.c["off_frac"] and not self._still_visible(an):
            self._off_n += 1
            if self._off_n >= self.c["off_frames"]:
                self.active = None
                self._mapped_entry = False
                self._footprint = self._visit_hues = None
        else:
            self._off_n = 0
        return event


_Pair = namedtuple("_Pair", "gap spread centers frame stem")


class JunctionTracker(object):
    """여러 스캔 줄에서 두 선을 잇고, 연속 프레임에서 갈라짐과 합류를 구별한다."""

    def __init__(self, cfg, *, mapping=False):
        self.c = cfg["junction"]
        self.patch_on = cfg["patch"]["on_frac"]
        self.mapping = mapping
        self.lw = None              # 조향 줄에서 라인 폭(px) 추정
        self.reset()

    def reset(self, keep_opening=False):
        """회전 시 전부 초기화하고 유턴 직후 억제 중에는 벌어지는 두 띠의 관측만 보존할 수 있다."""
        self.state = "one"
        self._pend = 0
        recent = self._history[-1:] if keep_opening else []
        self._history = recent if recent and recent[0].spread > 0 else []
        self._closing = False
        self._last_gap = None
        self._peak_gap = None
        self._pair_slopes = []      # two 상태에서 (내 선, 다른 선) 기울기(교차 판단)
        self._two_frames = 0        # 이번 two 상태가 이어진 프레임 수
        self._entry_gap = None
        self.last_onset = None      # 마지막 1->2 순간 정보 {ratio, trend, slanted}
        self.just_changed = False   # 이번 프레임에 조각 수 상태가 바뀜(confirm_frames 늦게 확정됨)
        self._fork_n = 0
        self.fork_ahead = False     # 앞에 갈래(split)가 보임(디버그 표시용)
        self.in_split = False       # 갈라진 직후 두 가지 사이를 지나는 중
        self._arms = self.remaining = None
        self.side = {"left": 0, "right": 0}

    @property
    def active(self):
        return self.state == "two" or self.fork_ahead

    def lw_or(self, an):
        return self.lw or 0.06 * an.w

    def _fork(self, an):
        k = self.c["fork_gap_k"]
        for i in range(an.ctrl_idx):
            up, lo = an.rows[i][1], an.rows[i + 1][1]
            if len(up) == 2 and len(lo) == 1:
                lw = an.widths[i + 1][0]
                if self.lw is not None:
                    lw = min(lw, 2.2 * self.lw)
                l, r = up
                if l - 0.5 * lw <= lo[0] <= r + 0.5 * lw and (r - l) <= k * max(lw, 1.0):
                    return True
        return False

    def _slope(self, an, x0):
        """조향 줄의 x0 조각을 위쪽(먼) 줄로 따라가 줄당 x 변화(px)를 잰다. 못 따라가면 None."""
        lw = self.lw_or(an)
        n = self.c["slant_rows"]
        x, k = x0, 0
        for i in range(an.ctrl_idx - 1, max(-1, an.ctrl_idx - 1 - n), -1):
            cand = an.rows[i][1]
            if not cand:
                break
            nx = min(cand, key=lambda v: abs(v - x))
            if abs(nx - x) > 3.0 * lw:
                break
            x, k = nx, k + 1
        return (x - x0) / k if k else None

    def _slanted_side(self, an, l, r):
        """조향 줄의 두 조각 중 화면에서 더 비스듬한 쪽(left/right)과 두 기울기."""
        slopes = [self._slope(an, l), self._slope(an, r)]
        if None in slopes:
            return None, slopes
        if abs(abs(slopes[0]) - abs(slopes[1])) < self.c["slant_min_px"]:
            return None, slopes
        return ("left" if abs(slopes[0]) > abs(slopes[1]) else "right"), slopes

    def _spread(self, an):
        """조향 줄에서 양쪽 띠를 각각 이어 본다. 먼 쪽 간격 - 가까운 쪽 간격."""
        def ribbons(row):
            return list(zip(an.rows[row][1], an.widths[row]))

        k = an.ctrl_idx
        origin = ribbons(k)
        ends = []
        span = 0
        stem = False
        for step in (-1, 1):
            prev = origin
            for d in range(1, self.c["slant_rows"] + 1):
                i = k + d * step
                if not 0 <= i < len(an.rows):
                    break
                runs = ribbons(i)
                if len(runs) < 2:
                    if step > 0 and runs:
                        y, v = runs[0]
                        stem = all(2 * abs(x - y) <= w + v for x, w in prev)
                    break
                # 각 띠는 이웃 줄에서 겹치는 가장 가까운 띠 하나와만 연결한다.
                links = [min(runs, key=lambda run: abs(run[0] - x)) for x, _ in prev]
                if links[0][0] >= links[1][0] or any(
                        2 * abs(x - y) > w + v for (x, w), (y, v) in zip(prev, links)):
                    break
                prev = links
                span += 1
            ends.append(prev[1][0] - prev[0][0])
        # 한 줄에만 난 틈이나 두 점만으로 방향을 정하지 않는다.
        return (ends[0] - ends[1] if span >= 2 else 0.), stem

    @staticmethod
    def _linked(xs, widths, ys, other_widths):
        """두 띠를 서로 바꾸지 않고 일대일로 이어 볼 수 있는가."""
        return (len(xs) == len(ys) == 2 and
                all(2 * abs(x - y) <= w + v
                    for x, w, y, v in zip(xs, widths, ys, other_widths)))

    def _far_gap(self, frame, check_width=False):
        """Distance between two stripes traced continuously to the far row."""
        k = frame.ctrl_idx
        top = k - self.c["slant_rows"]
        if not 0 <= top < k:
            return None
        for i in range(k, top, -1):
            near, far = frame.widths[i], frame.widths[i-1]
            if not self._linked(frame.rows[i][1], near, frame.rows[i-1][1], far):
                return None
            # Glare can split one stripe. At a short transverse stub the
            # component suddenly absorbs the entire width of that stub.
            if check_width and any(max(a, b) > 2*min(a, b) for a, b in zip(near, far)):
                return None
        left, right = frame.rows[top][1]
        return right-left

    def visible_spur_split(self, side):
        """A genuine curved entry has a common stem and two diverging arms."""
        if ((self.last_onset or {}).get("slanted") != side
                or not any(h.stem for h in self._history)):
            return False
        for h in self._history:
            gap = self._far_gap(h.frame, check_width=True)
            if gap is None or gap < h.gap + .5*max(h.frame.widths[h.frame.ctrl_idx]):
                return False
        return True

    def _visible_arms(self):
        """공통 줄기가 안 보일 때 조향 줄에서 먼 줄까지 같은 두 띠가 열리는지 확인."""
        first = self._history[0]
        # 기울어진 패치의 곁가지는 두 선처럼 보일 수 있다. 이때는 공통
        # 줄기를 직접 본 경우에만 기존의 T자·역방향 분기 판정으로 보낸다.
        if any(max(h.frame.patch_fracs.values(), default=0.) >= self.patch_on
               for h in self._history):
            return False
        # 두 선 모두 전방까지 이어지고, 전방 간격도 시간에 따라 벌어져야 한다.
        # 한 줄의 틈, 횡선 또는 한쪽 선의 굵기 변화만으로는 분기를 만들지 않는다.
        far = []
        for sample in self._history:
            gap = self._far_gap(sample.frame)
            if gap is None or sample.spread <= 0 or gap <= sample.gap:
                return False
            far.append(gap)
        if far[-1] - far[0] < self.c["split_trend_px"]:
            return False
        if first.gap < self.c["split_max_k"] * self.lw_or(first.frame):
            return True

        # 선폭을 작게 추정했을 때는 간격만으로 버리지 않는다. 한쪽은
        # 조향 줄 아래까지 이어지고, 반대쪽 끝이 조향 줄 안으로 들어와야 한다.
        widths = [h.frame.widths[h.frame.ctrl_idx] for h in self._history]
        for tip in (0, 1):
            if not all(p[tip] < q[tip] for p, q in zip(widths, widths[1:])):
                continue
            if all(self._continues_below(h.frame, 1 - tip) for h in self._history):
                return True
        return False

    @staticmethod
    def _continues_below(a, side):
        k = a.ctrl_idx
        x, w = a.rows[k][1][side], a.widths[k][side]
        for i in range(k + 1, len(a.rows)):
            links = [(y, v) for y, v in zip(a.rows[i][1], a.widths[i])
                     if 2 * abs(x - y) <= w + v]
            if len(links) != 1:
                return False
            x, w = links[0]
            if len(a.rows[i][1]) == 1:
                return True
        return False

    def _pair_motion(self, an, pair):
        """같은 두 띠가 화면 위로 갈수록, 또 접근하는 동안 벌어지는지 확인."""
        n = self.c["confirm_frames"]
        gap = pair[1] - pair[0]
        spread, stem = self._spread(an)
        if self._history and not self.mapping:
            prev = self._history[-1]
            if not self._linked(prev.centers, prev.frame.widths[prev.frame.ctrl_idx],
                                pair, an.widths[an.ctrl_idx]):
                self._history = []
        self._history.append(_Pair(gap, spread, pair, an, stem))
        self._history = self._history[-n:]
        if len(self._history) < n:
            return 0
        trend = gap - self._history[0].gap
        if (trend >= self.c["split_trend_px"]
                and sum(h.spread > 0 for h in self._history) > n // 2):
            if any(h.stem for h in self._history) or (not self.mapping and self._visible_arms()):
                return 1
        if trend <= -self.c["split_trend_px"]:
            if sum(h.spread < 0 for h in self._history) > n // 2:
                return -1
            # 먼 줄이 가려졌다면 바깥에서 들어오는 두 띠가 지속적으로
            # 좁혀질 때만 합류 후보로 잡는다. 실제 합류는 한 선으로 붙어야 확정.
            if (not self.mapping and self._history[0].gap >= self.c["split_max_k"] * self.lw_or(an)
                    and all(h.spread == 0 for h in self._history)
                    and all(a.gap > b.gap for a, b in zip(self._history, self._history[1:]))):
                return -1
        return 0

    def _start_pair(self, opening, lw):
        gap, _, pair, frame, _ = self._history[0]
        slanted, slopes = self._slanted_side(frame, *pair)
        self.last_onset = {"ratio": round(gap / lw, 2),
                           "trend": round(self._history[-1].gap - gap, 1),
                           "spread": [round(row.spread, 1) for row in self._history],
                           "slanted": slanted,
                           "slopes": [None if v is None else round(v, 1) for v in slopes]}
        self._entry_gap = gap
        # For map discovery, observations before pair confirmation establish
        # the pair. They cannot also prove that a wide gap subsequently closed.
        self._peak_gap = self._history[-1].gap if self.mapping else max(h.gap for h in self._history)
        self._two_frames = 0
        self._pair_slopes = []
        self.side = {"left": 0, "right": 0}
        self.in_split = opening
        self._arms = self.remaining = None
        if opening:
            self._remember_arms(self._history[-1].frame)
        self._closing = not opening
        self.state = "two"
        self.just_changed = True

    def _remember_arms(self, an):
        k = an.ctrl_idx
        self._arms = tuple(zip(an.rows[k][1], an.widths[k]))
        self.remaining = None

    def connected_pair(self, an, i):
        """Match both arm intervals in order, independently of steering."""
        if not self._arms:
            return False
        centers, widths = zip(*self._arms)
        return self._linked(centers, widths, an.rows[i][1], an.widths[i])

    def _survivor(self, x, width):
        """Only a unique overlap with the observed arms can identify an exit."""
        if self._arms:
            matches = [side for side, (cx, w) in zip(("left", "right"), self._arms)
                       if 2*abs(x-cx) <= w+width]
            if len(matches) == 1:
                return matches[0]

    def _end_pair(self, an, x, lw):
        events = []
        side = None
        if self.side["left"] != self.side["right"]:
            side = "left" if self.side["left"] > self.side["right"] else "right"
        if self.in_split:
            events.append({"type": "split", "side": side if self.mapping else self.remaining})
        gap = self._last_gap
        # 짧은 렌즈 모양에서는 벌어진 두 선이 다시 모여야만 합류도 기록한다.
        if self._closing and gap is not None:
            close = gap < self.c["join_k"] * lw
            observed = not self.mapping or self._two_frames + 1 >= self.c["confirm_frames"]
            converged = (observed and self._peak_gap - gap > 0.3 * lw
                         and gap < self.c["merge_conv_k"] * lw)
            # 급한 가지가 합류처럼 보이는 경우에는 붙은 뒤에도 가지 쪽으로 선이 휜다.
            vee = None
            if (not close and not self.in_split and side and self._two_frames <= self.c["vee_max_frames"]
                    and gap < self.c["merge_conv_k"] * lw and gap < self._entry_gap):
                cont = self._slope(an, x)
                th = self.c["vee_cont_px"]
                if cont is not None and (cont >= th if side == "left" else cont <= -th):
                    vee = "right" if side == "left" else "left"
            if vee:
                events.append({"type": "vee", "side": vee, "frames": self._two_frames,
                               "cont": round(cont, 1),
                               "gaps": [round(self._entry_gap / lw, 2), round(gap / lw, 2)]})
            elif close or converged:
                ps = self._pair_slopes
                slopes = tuple(sum(col) / len(ps) for col in zip(*ps)) if ps else None
                events.append({"type": "merge", "side": side, "slopes": slopes})
        self.state = "one"
        self.in_split = False
        self.just_changed = True
        self._last_gap = None
        self._closing = False
        return events

    def update(self, an, tracked_x=None):
        """보류 중에는 조향을 고르지 않고, 한 갈래에서 한 번만 선택 신호를 낸다."""
        self.just_changed = False
        self._fork_n = self._fork_n + 1 if self._fork(an) else 0
        self.fork_ahead = self._fork_n >= self.c["fork_frames"]
        segs = an.rows[an.ctrl_idx][1]
        ws = an.widths[an.ctrl_idx]
        if len(segs) == 1 and (self.lw is None or ws[0] < 1.5 * self.lw):
            self.lw = ws[0] if self.lw is None else 0.9 * self.lw + 0.1 * ws[0]
        if len(segs) != 2:
            self._history = []
            if self.in_split and not self.mapping:
                seen = self._survivor(segs[0], ws[0]) if len(segs) == 1 else None
                if seen and (self.last_onset or {}).get("route_side"):
                    # When a fork opens above the control row, the common
                    # stem below it cannot prove passage through either arm.
                    if RouteFork.pair_row(an, self) is not None:
                        seen = None
                if seen != self.remaining:
                    self._pend = 0
                self.remaining = seen
                if not seen and (self.last_onset or {}).get("route_side"):
                    # No inferred passage from the command, a common stem or a gap.
                    self._pend = 0
                    return []
            self._pend = self._pend + 1 if self.state == "two" and len(segs) == 1 else 0
            if self._pend >= self.c["confirm_frames"]:
                self._pend = 0
                return self._end_pair(an, segs[0], self.lw_or(an))
            return []

        self._pend = 0
        l, r = segs
        if self.in_split and (self.last_onset or {}).get("route_side") and not self.connected_pair(an, an.ctrl_idx):
            self._history = []
            self.remaining = None
            return []
        motion = self._pair_motion(an, (l, r))
        if self.state == "one":
            if not motion:
                return []
            self._start_pair(motion > 0, self.lw_or(an))
        else:
            self._two_frames += 1
            if self.in_split:
                self._remember_arms(an)
            ref = tracked_x if tracked_x is not None else an.w / 2.0
            mine_left = abs(l - ref) <= abs(r - ref)
            self.side["left" if mine_left else "right"] += 1
            sm, so = self._slope(an, l if mine_left else r), self._slope(an, r if mine_left else l)
            if sm is not None and so is not None:
                self._pair_slopes = (self._pair_slopes + [(sm, so)])[-4:]
            if motion < 0:
                self._closing = True
            elif motion > 0:
                self._closing = False
        self._peak_gap = max(self._peak_gap, r - l)
        self._last_gap = r - l
        return []


class RouteFork(object):
    """Corroborate an approaching mapped fork across neighbouring scan rows.

    Each row must independently pass the normal temporal opening test.
    Only the primary tracker emits events. Steering may use a nearby pair
    without modifying the raw image or the passive route observations.
    """
    def __init__(self, cfg):
        self.line = cfg["line"]
        self.patch_limit = cfg["patch"]["off_frac"]
        self.window = 2 * cfg["junction"]["confirm_frames"]
        self.trackers = [JunctionTracker(cfg) for _ in range(4)]
        self.reset()

    def reset(self):
        self.visit = None
        self.opened = {}
        self.tick = 0
        for tracker in self.trackers:
            tracker.reset()
            tracker.lw = None

    @staticmethod
    def _linked(an, i):
        return JunctionTracker._linked(an.rows[i][1], an.widths[i],
                                       an.rows[i+1][1], an.widths[i+1])

    def measure(self, an):
        """Recover partially lit tape within a mapped fork, keeping raw observations intact.

        Use the local floor on either side of the stripe and the measured
        tape/floor contrast. A single intensity cutoff can cut a continuous
        stripe in half. Do not reclassify colour patches or off-mat edges.
        """
        if (an.hsv is None or not an.mat_v or an.line_v is None
                or max(an.patch_fracs.values(), default=0.) >= self.patch_limit):
            return an
        lc = self.line
        lo, hi = lc["min_w_frac"] * an.w, lc["max_w_frac"] * an.w
        ys = [y for y, _ in an.rows]
        sv = an.hsv[ys, :, 1:]
        v = np.ascontiguousarray(sv[:, :, 1])
        floor = cv2.morphologyEx(v, cv2.MORPH_CLOSE, np.ones((1, int(hi) | 1), np.uint8))
        limit = np.minimum(floor, an.mat_v) - .5*(an.mat_v-an.line_v)
        dark = (v < limit) & (sv[:, :, 0] < lc["s_max"])
        view = copy.copy(an)
        view.rows, view.widths = list(an.rows), list(an.widths)
        for i, row in enumerate(dark):
            runs = [(a, b) for a, b in _runs(row, lc["gap_close_px"])
                    if lo <= b-a+1 <= hi and not (
                        (a <= 1 and "left" in an.dropped_sides) or
                        (b >= an.w-2 and "right" in an.dropped_sides))]
            if runs:
                view.rows[i] = (ys[i], [(.5*(a+b)) for a, b in runs])
                view.widths[i] = [b-a+1 for a, b in runs]
        return view

    def observe(self, an, main, visit, tracked):
        if (tracked is None or an.ctrl_idx < len(self.trackers)
                or main.state != "one" or main.just_changed
                or max(an.patch_fracs.values(), default=0.) >= self.patch_limit):
            visit = None
        if visit != self.visit:
            self.reset()
            self.visit = visit
        if visit is None:
            return False
        self.tick += 1
        start = an.ctrl_idx - len(self.trackers)
        for j, tracker in enumerate(self.trackers):
            view = copy.copy(an)
            view.ctrl_idx = start+j
            tracker.update(view, tracked)
            if not tracker.in_split:
                self.opened.pop(j, None)
            elif tracker.just_changed:
                self.opened[j] = self.tick

        # Confirm the same two ribbons arriving from far to near. Votes
        # from disconnected rows, a closing pair or an old fork expire.
        for end in (3, 2):
            times = [self.opened.get(j, 0) for j in range(end-2, end+1)]
            if (not times[0] or times != sorted(times) or times[-1] != self.tick
                    or self.tick-times[0] > self.window):
                continue
            top, bottom = start+end-2, start+end
            if not all(self._linked(an, i) for i in range(top, bottom)):
                continue
            far, near = an.rows[top][1], an.rows[bottom][1]
            if far[1]-far[0] <= near[1]-near[0]:
                continue
            # Both tracks could belong to a different lane. Their envelope
            # must still contain the incoming steering point.
            left, right = an.widths[bottom]
            if not near[0]-left/2. <= tracked <= near[1]+right/2.:
                continue
            source = self.trackers[end]
            main._history = list(source._history)
            main._start_pair(True, source.lw_or(an))
            main._last_gap = near[1]-near[0]
            main.last_onset["support_rows"] = [top, bottom]
            main.last_onset["route_side"] = visit[-1]
            return True
        return False

    @classmethod
    def pair_row(cls, an, main):
        """Find a connected pair in the same band used to confirm the fork."""
        for i in range(an.ctrl_idx, max(0, an.ctrl_idx-4), -1):
            if cls._linked(an, i-1) and (main is None or main.connected_pair(an, i)):
                return i

    def steering(self, an, side, main=None):
        """Bind the requested arm to a measurement, including explicit uncertainty."""
        k = an.ctrl_idx
        if side not in ("left", "right"):
            return an
        view = copy.copy(an)
        view.branch = (side, None)
        slot = 0 if side == "left" else 1
        i = self.pair_row(an, main)
        if i is not None:
            # A narrow fragment at the near edge must not displace the
            # centre of the same connected stripe one scan row above.
            if 2 * an.widths[i][slot] < an.widths[i-1][slot]:
                i -= 1
            view.ctrl_idx = i
            view.branch = (side, an.rows[i][1][slot])
        elif main and main.remaining == side and len(an.rows[k][1]) == 1:
            view.branch = (side, an.rows[k][1][0])
        return view


class MappingJunctionTracker(JunctionTracker):
    """지도를 새로 그릴 때는 두 선이 실제로 이어진 관측만 노드로 기록한다."""

    def __init__(self, cfg):
        super().__init__(cfg, mapping=True)


def _line_x(run, ref, lw, wide_k=2.2):
    """조각 하나에서 라인 중심 x. 넓은 조각(스퍼·교차가 붙은 것)은 ref 쪽 가장자리에서 반 라인폭 안쪽."""
    a, b = run
    if lw is None or (b - a + 1) <= wide_k * lw:
        return (a + b) / 2.0
    if abs(a - ref) <= abs(b - ref):
        return a + lw / 2.0
    return b - lw / 2.0


class TeeTracker(object):
    """조향 줄에서 라인 조각이 한쪽으로만 넓어지는 순간(옆으로 뻗은 스퍼가 지나감)을 잡는다."""

    def __init__(self, cfg):
        self.c = cfg["tee"]
        self._patch = cfg["patch"]
        self._blur_radius = (cfg["line"].get("blur") or 0)//2
        self._neutral = min(cfg["line"]["s_max"], cfg["patch"]["s_min"])
        self._patch_sat = cfg["patch"]["s_min"]
        self._reflected = None
        self._reflected_n = 0
        self._preview = self._oblique = None
        self._surface = None
        self._used_preview = False
        self.armed = True
        self._n = 0
        self._side_seen = None
        self._full = False
        self._off = 0
        self.last = None

    def _clear(self, an, x, lw, need=2):
        """조향 줄 위·아래(clear_rows 떨어진 줄)에는 내 선만 보통 폭으로 있어야 스퍼 띠로 본다.
        합류하며 넓어진 선이나 교차는 여러 줄에 걸쳐 넓거나 두 갈래라 여기서 걸러진다."""
        k = self.c["clear_rows"]
        clean, seen = 0, 0
        for i in (an.ctrl_idx - k, an.ctrl_idx + k):
            if i < 0 or i >= len(an.raw):
                continue
            seen += 1
            runs = an.raw[i]
            if len(runs) != 1:
                continue
            a, b = runs[0]
            if (b - a + 1) > 2.0 * lw or not (a - lw <= x <= b + lw):
                continue
            clean += 1
        return clean >= min(need, seen)

    @staticmethod
    def _join(runs, gap):
        """틈이 gap 이하인 이웃 조각을 하나로."""
        out = []
        for a, b in sorted(runs):
            if out and a - out[-1][1] - 1 <= gap:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        return out

    def _side(self, runs, an, tracked_x, lw, need, require_contact=False):
        """조향 줄 조각들로 스퍼 쪽(left/right)을 본다. 아니면 None."""
        if not runs:
            return None, None
        a, b = min(runs, key=lambda r: 0 if r[0] <= tracked_x <= r[1] else min(abs(r[0] - tracked_x), abs(r[1] - tracked_x)))
        # A detached bar can look arbitrarily long when measured from a
        # distant follower point. Only a separate 2-D fit may recover it.
        if require_contact and not a <= tracked_x <= b:
            return None, None
        width = b - a + 1
        ext_l = (tracked_x - a) - lw / 2.0
        ext_r = (b - tracked_x) - lw / 2.0
        if width > self.c["width_k"] * lw and self._clear(an, tracked_x, lw, need):
            big, small = max(ext_l, ext_r), min(ext_l, ext_r)
            if big > self.c["ext_k"] * lw and small < self.c["other_k"] * lw:
                return ("left" if ext_l > ext_r else "right"), {"width_k": round(width / lw, 1), "ext_k": round(big / lw, 1)}
        return None, None

    def _spur_side(self, an, x, lw, expected):
        """선반 진입 대기 중 좁게 고착된 선폭을 현재 프레임에서만 보완한다."""
        k, i = self.c["clear_rows"], an.ctrl_idx
        if k < 1 or i < k or i + k >= len(an.raw):
            return None, None
        # 조향선의 가로 가지는 폭 추정에서 제외한다. 위·아래가 모두 단일
        # 본선이고, 같은 추적점에서 그 사이 모든 줄이 이어져야 한다.
        upper, lower = an.raw[i-k], an.raw[i+k]
        if len(upper) != 1 or len(lower) != 1 or len(an.raw[i]) != 1:
            return None, None
        a, b = upper[0]
        c, d = lower[0]
        narrow, wide = sorted((b-a+1, d-c+1))
        if narrow <= 2.0 * lw or wide > 1.5 * narrow:
            return None, None
        if min(b, d) - max(a, c) + 1 < wide * .5:
            return None, None
        if not all(any(lo <= x <= hi for lo, hi in runs) for runs in an.raw[i-k:i+k+1]):
            return None, None
        measured = (narrow + wide) / 2.0
        side, info = self._side(an.raw[i], an, x, measured, 2)
        if side != expected:
            return None, None
        info["stem_width_px"] = measured
        return side, info

    @staticmethod
    def _tape_span(tape, y, x):
        """Connected tape containing the tracking point, with 3-row voting."""
        row = tape[y-1:y+2].sum(axis=0) >= 2
        return next(((l, r) for l, r in _runs(row, 2) if l <= x <= r), None)

    def _stem_pair(self, tape, x, outer, inner, control, margin=0):
        """Return two distinct cross-sections outside the arm, or reject."""
        anchor = self._tape_span(tape, outer, x)
        span = self._tape_span(tape, inner, x)
        if anchor is None or span is None:
            return None
        left, right = anchor
        width = right-left+1
        probe = left - width//4
        lo, hi = sorted((inner, control))
        # An arm edge inside the blur radius also contaminates the flank
        # even when it has not widened the measured stem yet.
        margin = min(margin, abs(control-inner)//2)
        edge = inner + (margin if inner < control else -margin)
        near, far = sorted((edge, control))
        touches = margin and probe >= 0 and tape[near:far+1, probe].all()
        if span[1]-span[0]+1 > 1.5*width or touches:
            # A diagonal arm may reach the inner probe. Only move it if
            # the extra tape connects to the arm on the requested side.
            if (probe < 0 or abs(span[1]-right) > width/2. or
                    (not touches and (span[0] > probe or not tape[lo:hi+1, probe].all()))):
                return None
            if abs(outer-inner) < 4:
                return None
            if margin:
                # Sample the outer third of the probe interval at any
                # resolution. Keep the two 3-row votes disjoint.
                gap = max(3, abs(outer-inner)//3)
                inner = outer + (gap if inner > outer else -gap)
            else:
                inner = (outer+inner)//2
            span = self._tape_span(tape, inner, x)
            if span is None:
                return None
        return [(outer, anchor), (inner, span)]

    def _patch_bar(self, an, x, expected, fragment_color=None, preview=False, chroma=False):
        """Check a visible branch against the local tape on a confirmed patch.

        Normally the global mask supplies the whole arm. When only its tip
        survives glare, verify continuous tape from that tip to the stem and
        the actual patch hue on both sides of all four stem probes.
        """
        i, k = an.ctrl_idx, self.c["clear_rows"]
        if (an.patch_roi is None or not an.mat_v or k < 2 or i-k < 1 or
                i+k >= len(an.rows) or an.dropped_sides):
            return None
        fragment = fragment_color is not None
        min_width = .05*an.w
        if fragment:
            if an.line_mask is None or (an.line_v is not None and not an.raw[i-int(preview)]):
                return None
        else:
            if len(an.raw[i]) != 1:
                return None
            a, b = an.raw[i][0]
            if (not a <= x <= b or (x-a > b-x) != (expected == "left")
                    or b-a+1 <= self.c["width_k"]*min_width):
                return None
        h, s, v = an.patch_roi
        top = an.h-len(s)
        y0, y1 = an.rows[i-k-1][0]-top, an.rows[i+k][0]-top
        if y0 < 1 or y1 >= len(s)-1:
            return None
        # Work in one orientation. A right turn must pass the same tests as
        # a left turn. The original runs and the follower's mask stay intact.
        if expected == "right":
            h, s, v = h[:, ::-1], s[:, ::-1], v[:, ::-1]
            x = an.w-1-x
            if not fragment:
                a, b = an.w-1-b, an.w-1-a
        if fragment:
            tape = (s < .6*self._neutral) & (v < .95*an.mat_v)
            if chroma:
                # S alone rises in shadow and falls under glare. S*V is
                # proportional to max(BGR)-min(BGR), invariant to a uniform
                # brightness offset. Keep absolute S and V caps as well.
                spread = s.astype(np.uint16)*v
                tape = ((s <= 7*self._neutral/10.) & (v < .95*an.mat_v)
                        & (spread < .6*self._neutral*(.9*an.mat_v)))
            dark = an.line_mask[top:]
            if expected == "right":
                dark = dark[:, ::-1]
        else:
            tape = (s < self._neutral) & (v < .8*an.mat_v)
        yc = an.rows[i-int(preview)][0]-top
        bar = self._tape_span(tape, yc, x)
        if bar is None:
            return None
        if fragment:
            a, b = bar
            if x-a <= b-x or b-a+1 <= self.c["width_k"]*min_width:
                return None
        # Keep both outer anchors and at least one original inner probe.
        upper_y, lower_y = an.rows[i-k][0]-top, an.rows[i+k-1][0]-top
        margin = self._blur_radius if fragment else 0
        upper = self._stem_pair(tape, x, y0, upper_y, yc, margin)
        lower = self._stem_pair(tape, x, y1, lower_y, yc, margin)
        if not upper or not lower or (upper[1][0] != upper_y and lower[1][0] != lower_y):
            return None
        bands = []
        for y, (l, r) in upper + lower:
            width = r-l+1
            half = width//2
            if not min_width <= width <= .25*an.w or not half or l < half or r+half >= an.w:
                return None
            for flank in (slice(l-half, l), slice(r+1, r+1+half)):
                if fragment:
                    if not self._patch_flank(h, s, v, (y, slice(l, r+1)), (y, flank),
                                             fragment_color, an.mat_v if chroma else None):
                        return None
                elif (np.median(s[y, flank]) < self._patch_sat or
                      np.median(v[y, l:r+1]) >= .8*np.median(v[y, flank])):
                    return None
            bands.append((l, r, width))
        widths = [w for _, _, w in bands]
        l, r = max(p[0] for p in bands), min(p[1] for p in bands)
        if max(widths) > 1.5*min(widths) or r-l+1 < .5*max(widths):
            return None
        # Require an unbroken dark, low-saturation core through the whole T.
        core = np.s_[y0:y1+1, l:r+1]
        if not np.all(tape[core].mean(axis=1) >= .6):
            return None
        w = sum(widths)/float(len(widths))
        # Check the full height for a connected opposite arm. At a skewed
        # crossing it may miss the steering row entirely. Allow the same
        # two-pixel gaps as for the tape span, and ignore single-row noise.
        limit = r + int(np.ceil(self.c["other_k"]*w))
        if limit >= an.w:
            return None
        check = np.s_[y0:y1+1, r:limit+1]
        other = tape[check]
        if fragment:
            # The tighter neutrality filter must not erase a darker or more
            # saturated opposite arm of a crossing.
            other = (other | (dark[check] != 0)
                     | ((s[check] < .6*self._neutral) & (v[check] < .95*an.mat_v))
                     | ((s[check] < self._neutral) & (v[check] < .8*an.mat_v)))
        opposite = np.count_nonzero(~other, axis=1) <= 2
        if np.any(opposite[1:] & opposite[:-1]):
            return None
        # The original mask can see very dark, saturated parts of the arm
        # that are absent in the neutral stem mask. Preserve that length.
        far, near = x-a, max(b-x, bar[1]-x)
        if (b-a+1 <= self.c["width_k"]*w or far-w/2 <= self.c["ext_k"]*w
                or near-w/2 >= self.c["other_k"]*w):
            return None
        info = {"width_k": round((b-a+1)/w, 1), "ext_k": round(far/w-.5, 1),
                "stem_width_px": w, "local_contrast": True}
        if preview:
            # Only a partly arrived arm can use the row ahead. It must
            # already extend to the correct side on the steering row.
            edge = self._tape_span(tape, an.rows[i][0]-top, x)
            if (edge is None or edge[1]-edge[0]+1 > self.c["width_k"]*w
                    or x-edge[0] <= (.5+self.c["ext_k"])*w
                    or edge[1]-x >= (.5+self.c["other_k"])*w):
                return None
        if fragment:
            # A thin scratch or a diagonal touching the control row is not a bar.
            radius = int(w/4)
            band = tape[yc-radius:yc+radius+1, a+radius:l]
            if (not radius or band.shape[0] != 2*radius+1 or band.shape[1] < w
                    or not np.all(band.mean(axis=0) >= .6)):
                return None
            tip = int(x - (.5+self.c["ext_k"])*w)
            if not self._dark_tip(an, (h, s, v), dark, (y0, yc, y1), a, tip, w, fragment_color):
                return None
            info["fragment"] = True
        return info

    def _dark_tip(self, an, hsv, dark, rows, start, end, width, color):
        """Verify a dark segment beyond the minimum arm extension."""
        top, mid, bottom = rows
        region = np.s_[mid-1:mid+2, start:end+1]
        # Use original pixels, never rows filled by _patch_stripes.
        mask = dark[region].sum(axis=0) >= 2
        if any(b-a+1 >= .5*width for a, b in _runs(mask, 0)):
            return True
        if an.line_v is not None:
            return False
        # Global low-contrast mode has no tape estimate. Require the dark
        # tip itself to be between two shoulders of the confirmed hue.
        h, s, v = hsv
        mask = (v[region] < .7*an.mat_v).sum(axis=0) >= 2
        size = int(np.ceil(.5*width))
        for a, b in _runs(mask, 0):
            if b-a+1 >= size:
                probe = slice(start+b+1-size, start+b+1)
                if all(self._patch_flank(h, s, v, (mid, probe), (y, probe), color)
                       for y in (top, bottom)):
                    return True
        return False

    def _patch_flank(self, h, s, v, middle, flank, color, mat_v=None):
        hue, sat, val = h[flank], s[flank], v[flank]
        same = np.zeros_like(hue, dtype=bool)
        for low, high in self._patch["colors"].get(color, ()):
            same |= (hue >= low) & (hue <= high)
        coloured = sat >= .6*self._patch_sat
        if mat_v is not None:
            # A bright shoulder must still have the requested hue, real
            # colour contrast, and separation from the tape on this row.
            coloured |= ((sat >= .5*self._patch_sat)
                         & (sat.astype(np.uint16)*val >= .6*self._patch_sat*mat_v))
        same &= coloured & (val >= self._patch["v_min"])
        # More than half the flank must exceed the colour threshold,
        # including any pixels whose saturation was diluted by glare.
        return (2*np.count_nonzero(same) > len(hue)
                and np.median(s[middle]) < .65*max(.6*self._patch_sat, np.median(sat))
                and np.median(v[middle]) < .85*np.median(val))

    def _oblique_bar(self, an, x, side, color):
        """Two separate upper stripes must meet one continuous lower stem."""
        i, k = an.ctrl_idx, self.c["clear_rows"]
        if (an.patch_roi is None or an.line_mask is None or not an.mat_v
                or an.dropped_sides or k < 2 or i-k < 1 or i+k >= len(an.rows)):
            return None
        h, s, v = an.patch_roi
        top = an.h-len(v)
        start = max(1, self._blur_radius)
        upper, control, lower, end = (an.rows[j][0]-top for j in (i-k-1, i, i+k-1, i+k))
        if (upper-start < .025*an.w or not upper < control < lower < end < len(v)-1):
            return None
        dark = an.line_mask[top:]
        if side == "left":
            h, s, v, dark = h[:, ::-1], s[:, ::-1], v[:, ::-1], dark[:, ::-1]
            x = an.w-1-x
        tape = (s < .6*self._neutral) & (v < .95*an.mat_v)
        stem, arm = [], []
        for y in (start, upper, lower, end):
            row = tape[y-1:y+2].sum(axis=0) >= 2
            spans = [tee_geometry.Strip(y, l, r) for l, r in _runs(row, 2)
                     if r-l+1 >= .05*an.w]
            if len(spans) != (2 if y <= upper else 1) or any(b.width > .25*an.w for b in spans):
                return None
            stem.append(spans[0])
            if len(spans) == 2:
                b = spans[1]
                if np.count_nonzero(dark[y, b.left:b.right+1]) < .5*b.width:
                    return None
                arm.append(b)
        opposite = tape | (dark != 0) | ((s < self._neutral) & (v < .8*an.mat_v))
        result = tee_geometry.fit(stem, arm, tape, opposite, control, x, self.c)
        if result is None:
            return None
        for b in stem + arm:
            d = b.width//4
            if not d or b.left < d or b.right+d >= an.w:
                return None
            for flank in (slice(b.left-d, b.left), slice(b.right+1, b.right+1+d)):
                if not self._patch_flank(h, s, v, (b.y, slice(b.left, b.right+1)), (b.y, flank), color):
                    return None
        if side == "left":
            result["stem_x"] = an.w-1-result["stem_x"]
            result["stem_slope"] *= -1
        return result

    def _surface_bar(self, an, x, side, color, previous):
        """Only a strong destination patch may activate the wide-field test."""
        i, k = an.ctrl_idx, self.c["clear_rows"]
        if (getattr(an, "hsv", None) is None or an.line_mask is None or not an.mat_v
                or an.dropped_sides or i < 2*k+1 or k < 2 or i+k >= len(an.rows)
                or an.patch_fracs.get(color, 0.) < self._patch["on_frac"]):
            return None
        probes = [an.rows[j][0] for j in (i-2*k-1, i-2*k, i+k)]
        probes.append((probes[-1]+an.h-1)//2)
        if probes[-1]-probes[-2] < 3 or probes[1]-probes[0] < 3:
            return None
        hsv, dark = an.hsv, an.line_mask
        if side == "right":
            hsv, dark, x = hsv[:, ::-1], dark[:, ::-1], an.w-1-x
        # A fit needs a real dark tip on the requested side. Skip building
        # the colour masks during the long approach on a single stripe.
        if not np.any(dark[probes[0]:probes[-1]+1, :max(0, int(x-.08*an.w))]):
            return None
        hue = hsv[:, :, 0]
        same = np.zeros_like(hue, dtype=bool)
        for lo, hi in self._patch["colors"].get(color, ()):
            same |= (hue >= lo) & (hue <= hi)
        same &= (hsv[:, :, 1] >= self._patch_sat) & (hsv[:, :, 2] >= self._patch["v_min"])
        fit = tee_geometry.surface(hsv, dark, an.mat_v, probes, an.rows[i][0], x,
                                   same, self._neutral, self.c)
        if fit is None:
            return None
        if side == "right":
            fit["stem_x"] = an.w-1-fit["stem_x"]
            fit["stem_slope"] *= -1
            fit["arm_slope"] *= -1
        count, key = 1, (color, side)
        if previous and previous[0] == key:
            old = previous[1]
            width = fit["stem_width_px"]
            if (abs(old["stem_x"]-fit["stem_x"]) < .35*width
                    and abs(old["stem_width_px"]-width) < .2*width
                    and abs(old["stem_slope"]-fit["stem_slope"]) < .2
                    and abs(old["arm_slope"]-fit["arm_slope"]) < .2
                    and -.1*width <= fit["offset_y_px"]-old["offset_y_px"] <= .45*width):
                count += previous[2]
        self._surface = (key, fit, count)
        if count >= max(2, self.c["confirm_frames"]):
            return fit

    def approach_x(self, an, previous, side, width, clear=False):
        """Follow the continuous boundary of the stem up to the drive axle.

        Observe the same boundary on three rows. Never transfer a missing
        stem to the only remaining dark blob (often the shelf arm).
        """
        if (previous is None or an.patch_roi is None or an.line_mask is None
                or not an.mat_v or an.dropped_sides or an.ctrl_idx < 2):
            return None
        _, s, v = an.patch_roi
        top = an.h-len(v)
        tape = ((s < .6*self._neutral) & (v < .95*an.mat_v)) | (an.line_mask[top:] != 0)
        if side == "left":
            tape = tape[:, ::-1]
            previous = an.w-1-previous
        edge = None
        broad = 0
        for i in range(an.ctrl_idx, an.ctrl_idx-3, -1):
            y = an.rows[i][0]-top
            if y < 1 or y >= len(v)-1:
                return None
            row = tape[y-1:y+2].sum(axis=0) >= 2
            # Constrain the non-branch edge before choosing a component.
            # Ignore a remote shadow. A glint may narrow one or two rows
            # only if their remaining edge agrees with the wider section.
            ref = previous-.5*width if edge is None else edge
            spans = []
            for l, r in _runs(row, 2):
                size = r-l+1
                limit = (.65 if edge is None else .4) if size >= .6*width else .16
                if l > 1 and size >= round(.3*width) and abs(l-ref) <= limit*width:
                    spans.append((l, r))
            if not spans and clear:
                # After the bar has cleared, a low-chroma patch can merge
                # into the tape in the supplemental mask. Require a unique
                # full-width raw stripe on the very same boundary.
                for a, b in an.raw[i]:
                    l, r = (an.w-1-b, an.w-1-a) if side == "left" else (a, b)
                    if (l > 1 and r < an.w-2 and .7*width <= r-l+1 <= 1.3*width
                            and abs(l-ref) <= .25*width):
                        spans.append((l,r))
            if len(spans) != 1:
                return None
            l, r = spans[0]
            broad += int(r-l+1 >= .6*width)
            if edge is None:
                target = l + (r-l if .75*width <= r-l <= 1.2*width else width)/2.
            edge = l
        if not broad:
            return None
        return an.w-1-target if side == "left" else target

    @staticmethod
    def _matches_preview(preview, key, x, local):
        if not preview or preview[0] != key or not local or not local.get("fragment"):
            return False
        width = local["stem_width_px"]
        return abs(preview[1]-width) < .25*width and abs(preview[2]-x) < .5*width

    def _confirmed_bar(self, an, x, side, color, previous, preview, oblique):
        key = (color, side)
        local = None
        if an.patch_fracs.get(color, 0.) >= self._patch["on_frac"]:
            local = self._patch_bar(an, x, side)
        if local is None:
            local = self._patch_bar(an, x, side, color)
        # Compensate glare only along a verified approach. An isolated
        # brighter shoulder must never advance the ordinary turn timing.
        continuing = previous == key and self._used_preview
        if local is None and (preview or continuing):
            candidate = self._patch_bar(an, x, side, color, chroma=True)
            if continuing or self._matches_preview(preview, key, x, candidate):
                local = candidate
        if local is None:
            local = self._oblique_bar(an, x, side, color)
        if local is None:
            lead = self._patch_bar(an, x, side, color, preview=True, chroma=True)
            if lead is not None:
                self._preview = (key, lead["stem_width_px"], x)
            return None

        width = local["stem_width_px"]
        self._reflected = key
        self._oblique = local if local.get("oblique") else None
        same = previous == key and bool(oblique) == bool(self._oblique)
        if same and oblique:
            same = (abs(oblique["stem_x"]-local["stem_x"]) < .5*width
                    and abs(oblique["stem_width_px"]-width) < .3*width
                    and abs(oblique["stem_slope"]-local["stem_slope"]) < .25)
        if same:
            self._reflected_n += 1
        else:
            # A preview never confirms by itself and expires after one frame.
            self._used_preview = self._matches_preview(preview, key, x, local)
            self._reflected_n = 2 if self._used_preview else 1
        if self._reflected_n < max(2, self.c["confirm_frames"]):
            return None
        if self._used_preview:
            local["preview"] = True
        return local

    def update(self, an, tracked_x, lw, expected_side=None, confirmed_patch=None):
        """반환: None 또는 {"type": "tee", "side": left|right}

        한 프레임을 두 기준으로 본다. 엄격(full): 조각 그대로, 위·아래 확인 줄 둘 다 보통 폭.
        느슨(loose): 좁은 틈(join_gap_k)으로 끊긴 조각을 잇고, 확인 줄은 하나만 보통 폭이어도 됨.
        같은 쪽으로 confirm_frames 프레임 연속(엄격이나 느슨)이고 그중 하나라도 엄격이면 스퍼.
        모서리를 막 돌아 비스듬히 만난 스퍼는 띠가 위·아래 줄에 걸치거나 이음 자리가 살짝 끊겨 엄격 기준이
        한 프레임씩만 맞아 확인이 안 됐다(새 매트 N01, 모서리 끝에서 17cm). 느슨 기준만으로 세면 갈림길
        시작이 스퍼로 잡힌다(예전 매트에서 확인)."""
        prev, preview, oblique = self._reflected, self._preview, self._oblique
        surface, self._surface = self._surface, None
        self._reflected = self._preview = self._oblique = None
        if lw is None or tracked_x is None:
            return None
        raw = an.raw[an.ctrl_idx]
        approaching = expected_side in ("left", "right") and self.armed
        hit, meas = self._side(raw, an, tracked_x, lw, 2, approaching)
        if hit is None and approaching:
            hit, meas = self._spur_side(an, tracked_x, lw, expected_side)
            if hit is None and confirmed_patch is not None:
                local = self._confirmed_bar(an, tracked_x, expected_side, confirmed_patch,
                                            prev, preview, oblique)
                if local is None:
                    local = self._surface_bar(an, tracked_x, expected_side, confirmed_patch, surface)
                if local is not None:
                    self.last = local
                    self.armed, self._off, self._n = False, 0, 0
                    return {"type": "tee", "side": expected_side}
        full = hit is not None
        if not full and self.c.get("join_gap_k", 0.0) > 0:
            hit, meas = self._side(self._join(raw, self.c["join_gap_k"] * lw), an, tracked_x, lw,
                                   self.c.get("loose_clear_need", 1), approaching)
        if hit:
            self.last = meas
            self._off = 0
            if self.armed:
                if hit == self._side_seen:
                    self._n += 1
                    self._full = self._full or full
                else:
                    self._n, self._full = 1, full
                self._side_seen = hit
                if self._n >= self.c["confirm_frames"] and self._full:
                    self.armed = False
                    return {"type": "tee", "side": hit}
        else:
            self._n = 0
            self._full = False
            self._side_seen = None
            self._off += 1
            if self._off >= self.c["rearm_frames"]:
                self.armed = True
        return None


class Follower(object):
    """라인 위 목표점을 고르고 좌우 모터 명령을 만든다."""

    def __init__(self, cfg, *, mapping=False):
        self.c = cfg["follow"]
        self.mapping = mapping
        self.last_x = None
        self.prev_err = 0.0
        self.rejected = 0       # 이번 프레임에 버린 조각 수(디버그용)
        self.missed = 999       # 라인을 못 본 연속 프레임 수
        self.reacquiring = False
        self._edge = None
        self._exit = None
        self.track = LineMemory()
        self._choice = None
        self.switched = self.uncertain = False
        self._scale = 1.0

    def reacquire(self):
        """Discard pre-hold steering history. Wait for a fresh longitudinal track."""
        self.last_x = self.prev_err = None
        self.missed = 0
        self.reset_corner()
        self.reacquiring = True

    def reset_corner(self):
        self._edge = self._exit = None
        self.track.reset()
        self._choice = None
        self.switched = self.uncertain = False
        self._scale = 1.0

    def search_direction(self):
        """Only a tracked exit warrants a pivot. An edge coordinate alone does not."""
        return self._exit

    @staticmethod
    def _continued_band(an, old, x):
        """At a merge both near strands can touch the same control band.

        Continue a track already inside it if both adjacent rows overlap.
        This is insufficient evidence to start from rest or pivot.
        """
        i = an.ctrl_idx
        if old is None or not 0 < i < len(an.raw)-1:
            return False
        for a, b in an.raw[i]:
            if 1 < a <= old <= b < an.w-2 and a <= x <= b:
                return all(any(l <= b and r >= a for l, r in an.raw[j]) for j in (i-1, i+1))
        return False

    @staticmethod
    def _supported(an, x):
        """Look for a longitudinal stripe, including one curving out of view."""
        start = 0
        for i, runs in enumerate(an.raw):
            width = next((b-a+1 for a, b in runs if a > 1 and b < an.w-2 and a <= x <= b), None)
            if width is None:
                start = i+1
            elif i-start >= 2 and an.rows[i][0]-an.rows[start][0] >= width:
                return True
        # A bend can be very wide in a horizontal slice. Follow its two
        # visible boundaries across rows instead of testing a fixed column.
        i = an.ctrl_idx
        seed = next(((a, b) for a, b in an.raw[i] if 1 < a <= x <= b < an.w-2), None)
        if seed is None:
            return False

        def end(step):
            j, run = i, seed
            while 0 <= j+step < len(an.raw):
                linked = [(a, b) for a, b in an.raw[j+step]
                          if 1 < a <= run[1] and run[0] <= b < an.w-2]
                if len(linked) != 1:
                    break
                run = linked[0]
                j += step
            return j, run

        top, far = end(-1)
        bottom, near = end(1)
        height = an.rows[bottom][0] - an.rows[top][0]
        span = math.hypot(height, (sum(near) - sum(far)) / 2.)
        # Project horizontal width onto the normal of the observed segment.
        width = min(far[1]-far[0], near[1]-near[0]) + 1
        return bottom-top >= 2 and height > 0 and span >= width * height / span

    def _ok(self, run, x, w):
        """마지막 라인 위치에서 갑자기 멀리 있는 조각은 받지 않는다(화면 옆 끝에 붙은 조각은 더 엄하게).
        급커브에서 라인이 화면 밖으로 나간 순간, 반대편 끝이나 먼 줄에 보이는 매트 밖 바닥(어두움)을
        라인으로 잡아 계속 그쪽으로 도는 것을 막는다."""
        a, b = run
        lim = self.c.get("jump_frac", 0.3) if (a <= 1 or b >= w - 2) else self.c.get("max_jump_frac", 0.5)
        if self.missed == 0 or self.reacquiring:
            lim = min(lim, self.c.get("track_jump_frac", 0.2))
        return abs(x - self.last_x) <= lim * w

    def edge_side(self, w):
        """마지막으로 본 라인이 화면 옆 끝 근처였으면 그 쪽(left/right), 아니면 None."""
        if self.last_x is None:
            return None
        f = self.c.get("edge_frac", 0.3)
        if self.last_x < f * w:
            return "left"
        if self.last_x > (1.0 - f) * w:
            return "right"
        return None

    def target(self, an, choice=None, lw=None, near_only=False, through_side=None, handoff=False):
        """Keep map constraints on steering only. A confirmed branch takes priority."""
        old, before = self.last_x, self.track.side
        self._scale = 1.0
        self.uncertain = False
        self.switched = choice != self._choice
        self._choice = choice
        if choice or self.mapping or near_only:
            through_side = None
        if an.branch is not None and choice and not self.mapping:
            # The paired observation already established identity. Never
            # re-filter by width or fall back to the remaining opposite arm.
            if before:
                self.track.reset()
            self._edge = self._exit = None
            planned, measured = an.branch
            x = measured if planned == choice else None
            if x is None:
                self.prev_err = None
                self.uncertain = True
                self.missed += 1
                return None
            self.last_x, self.missed, self.reacquiring = x, 0, False
        elif not through_side:
            if before:
                self.track.reset()
            x = self._target(an, choice, lw, near_only)
        else:
            self._edge = self._exit = None
            if old is None:
                self.last_x = an.w / 2.
            minimum = (lw or 0.) * self.c.get("min_w_k", .3)
            x = self.track.select(an, minimum, self.last_x, self._ok, through_side, lw, handoff)
            if x is None:
                self.uncertain = True
                self.prev_err = None
                self.missed += 1
                self.last_x = old
                return None
            self.last_x, self.missed, self.reacquiring = x, 0, False
        if not self.mapping and x is not None and old is not None:
            # A reference change is not lateral velocity. Reduce both
            # tracks together for a displacement larger than a tape width.
            shift = abs(x-old)
            if lw and shift > lw and (through_side or before) and not choice and not near_only:
                self.switched = self.uncertain = True
                self._scale = lw / shift
            if self.switched or before != through_side:
                self.prev_err = None
        return x

    def _target(self, an, choice, lw, near_only):
        """조향 목표 x(px). choice가 left/right면 갈림길에서 그쪽 가지를 택한다.
        lw(라인폭 px)를 주면 스퍼·교차로 넓어진 조각에서 내 선 쪽 가장자리를 쓴다.
        near_only: 조향 줄과 그보다 가까운 줄에서만 찾는다(라인을 찾아 회전하는 중. 먼 줄에는 매트 밖이 보일 수 있음)."""
        old = self.last_x
        if self.last_x is None:
            self.last_x = an.w / 2.0
        ctrl_segs = an.rows[an.ctrl_idx][1]
        wmin = self.c.get("min_w_k", 0.3) * lw if lw else 0.0
        if wmin and an.widths:
            ctrl_segs = [c for c, wd in zip(ctrl_segs, an.widths[an.ctrl_idx]) if wd >= wmin]
        x = None
        if choice in ("left", "right") and len(ctrl_segs) >= 2:
            x = ctrl_segs[0] if choice == "left" else ctrl_segs[-1]
        # A transverse remnant may be the only near run. A connected stem
        # aligned with our track wins over it, but never over a planned fork,
        # a real near track, or the near-only search during a turn.
        unplanned = choice is None and not near_only
        # During discovery a broad transverse band still carries the tracked
        # near edge. Switching to a distant recovery row here changes the path
        # into the next junction. A missing band still needs the recovery row.
        keep_edge = False
        if (self.mapping and an.stem is not None and old is not None and not self.missed
                and not self.reacquiring and not ctrl_segs and an.raw and len(an.raw[an.ctrl_idx]) == 1):
            a, b = an.raw[an.ctrl_idx][0]
            keep_edge = (a == 0) != (b == an.w - 1) and a <= old <= b
        if unplanned and an.stem is not None and len(ctrl_segs) < 2 and not keep_edge:
            _, run = an.stem
            cx = (run[0] + run[1]) / 2.
            if (run[1] - run[0] + 1 >= wmin and self._ok(run, cx, an.w)
                    and (not ctrl_segs or not self._supported(an, ctrl_segs[0]))):
                x = cx
        local = x is not None and unplanned
        if x is None:
            # 조향 줄 -> 그보다 가까운 줄 -> 먼 줄 순서로 찾는다
            order = [an.ctrl_idx] + list(range(an.ctrl_idx + 1, len(an.rows)))
            if not near_only:
                order += list(range(an.ctrl_idx - 1, -1, -1))
            self.rejected = 0
            runs_by_row = an.raw_all or an.raw
            for i in order:
                if runs_by_row:
                    cand = []
                    for r in runs_by_row[i]:
                        cx = _line_x(r, self.last_x, lw)
                        if (r[1] - r[0] + 1) >= wmin and self._ok(r, cx, an.w):
                            cand.append(cx)
                        else:
                            self.rejected += 1
                else:
                    cand = an.rows[i][1]
                if cand:
                    x = min(cand, key=lambda s: abs(s - self.last_x))
                    break
        side = None
        if x is not None:
            self.last_x = float(x)
            side = self.edge_side(an.w)
            supported = local or (bool(side or self.reacquiring) and self._supported(an, x))
            if unplanned and (side or self.reacquiring) and not supported:
                if self.reacquiring or self.missed or not self._continued_band(an, old, x):
                    self.last_x = old
                    x = None
        if x is not None:
            self.reacquiring = False
            # A sharp bend carries a trace toward the same side across
            # frames. Never infer a corner from a single lateral fragment.
            self._exit = None
            if side and supported and self._edge == side and self.missed == 0 and old is not None:
                if abs(x - an.w/2.) > abs(old - an.w/2.):
                    self._exit = side
            self._edge = side if supported else None
            self.missed = 0
        else:
            if self.reacquiring:
                self.last_x = None
            self.missed += 1
        return x

    def command(self, x, w, dt):
        if x is None:
            return 0.0, 0.0
        err = (x - w / 2.0) / (w / 2.0)
        if self.prev_err is None:       # 라인을 다시 잡은 첫 프레임: 미분항이 튀지 않게
            self.prev_err = err
        d = (err - self.prev_err) / max(dt, 1e-3)
        self.prev_err = err
        turn = self.c["kp"] * err + self.c["kd"] * d
        base = self.c["base_speed"] * max(0.4, 1.0 - self.c["slow_k"] * abs(err))
        m = self.c["max_cmd"]
        left, right = base + turn, base - turn
        lo = self.c.get("min_track", 0.0)
        if lo and min(left, right) < lo:
            # 안쪽 궤도를 거의 세우면 바깥 궤도 혼자 차체를 비틀어야 해서 실물에서 멈췄다.
            # 좌우 차이(회전 정도)는 그대로 두고 둘 다 올려 양쪽이 같이 밀며 돌게 한다
            up = lo - min(left, right)
            left, right = left + up, right + up
        left = max(-m, min(m, left))
        right = max(-m, min(m, right))
        return self._scale * left, self._scale * right


def draw_debug(bgr, an, follower=None, junction=None, patch=None, text=None, tee=None):
    """검출 결과를 그린 디버그 이미지."""
    img = bgr.copy()
    for i, (y, segs) in enumerate(an.rows):
        col = (0, 200, 255) if len(segs) == 2 else (0, 255, 0)
        if i == an.ctrl_idx:
            cv2.line(img, (0, y), (an.w, y), (255, 120, 0), 1)
        for xs in segs:
            cv2.circle(img, (int(xs), y), 3, col, -1)
    if follower is not None and follower.last_x is not None:
        y = an.rows[an.ctrl_idx][0]
        cv2.drawMarker(img, (int(follower.last_x), y), (0, 0, 255), cv2.MARKER_CROSS, 14, 2)
    lines = []
    if patch is not None and patch.active:
        lines.append("patch:" + patch.active)
    if junction is not None:
        lines.append("ctrl:%s%s%s" % (junction.state, " FORK" if junction.fork_ahead else "",
                                       " in_split" if junction.in_split else ""))
    if tee is not None and not tee.armed:
        lines.append("tee:" + str(tee._side_seen))
    if text:
        lines.append(text)
    for i, t in enumerate(lines):
        cv2.putText(img, t, (4, 14 + 14 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 3)
        cv2.putText(img, t, (4, 14 + 14 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1)
    return img
