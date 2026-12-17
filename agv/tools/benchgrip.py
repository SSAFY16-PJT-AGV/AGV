# -*- coding: utf-8 -*-
"""선반 없이 물체 하나로 "마커 인식 -> 팔로 집기"만 확인한다(주행·서버·선반 칸 마커 없이).

받침(책·상자, 높이 약 150mm) 위에 ArUco 마커를 붙인 물체 하나를 두고 쓴다. 바닥에 둔 물체는 못 집는다
(그리퍼가 2번 축보다 50mm 넘게 내려가면 카메라와 부딪힘 -> 바닥에서 약 100mm 아래는 안 됨).

    # 1) 인식만: 관측 자세로 10장 보고 물체 위치·집을 점·팔이 닿는지 출력(1·5번만 관측 자세로)
    python3 -m agv.tools.benchgrip look
    # 2) 물체를 치우고, 집을 점 위 30mm로 그리퍼를 보내 자로 잰다(인식 오차와 팔 오차를 따로 봄)
    python3 -m agv.tools.benchgrip reach --dz 30 --enable-arm
    #    ... 집을 점 높이로(--dz 0). 그리퍼 가운데가 목표와 어긋난 만큼 --tcp-dx/--tcp-dz로 보정
    # 3) 집기: 보기 -> 열기 -> 뒤에서 접근 -> 밀어 넣기 -> 닫기 -> 들기 -> 다시 보기 -> 내려놓기 -> 주행 자세
    python3 -m agv.tools.benchgrip grip --enable-arm --speed 60
    # 계산만(서보 안 움직임). 노트북에서 저장한 사진으로도
    python3 -m agv.tools.benchgrip grip --dry-run --no-arm --camera "image:data/benchgrip/<시각>/raw_*.png"

reach·grip은 --enable-arm을 붙여야 팔(2·3·4번)을 움직인다. 안 붙이면 보낼 각도만 출력한다(1·5번 관측 자세는
shelfcheck처럼 움직임. --no-arm이면 그것도 안 함).

좌표는 로봇 몸체 기준(원점 차체 회전 중심 바닥, x 앞, y 왼쪽, z 위, mm). 카메라 -> 몸체 변환, 마커 크기,
물체 크기는 shelfcheck와 같은 agv/config/perception.json(+ 로봇 파일 config/robots/<ID>/perception.json).

팔 역기구학은 Waveshare SCSCtrl.TTLServo.xyInput과 같은 계산(링크 90mm·160mm, 2번 축 기준 평면 좌표
X 앞, Y 위)이고, 각도는 agv.arm.move(1·2·3·4·5번, 방향 1)로 보낸다. 그리퍼는 4번(열림 0도, 닫힘 -90도).
닫을 때는 Waveshare 게임패드 예제처럼 닫힘 쪽으로 보낸 뒤 멈춰 그 자리를 잡고(계속 밀면 서보가 뜨거워짐),
멈춘 각도가 닫힘 끝에 가까우면 "헛잡음"으로 본다.

카메라는 기본으로 캡처 해상도(1280x720)로 찍는다(마커 한 변 약 110px). --drive-res면 주행 해상도(320x240).

결과 폴더(data/benchgrip/<시각>/): raw_*.png, debug_*.png, report.json.
Python 3.6 호환.
"""
from __future__ import division, print_function

import argparse
import glob
import io
import json
import math
import os
import sys
import time

import cv2
import numpy as np

from ..explore import ROOT, add_config_args, settings_from_args
from ..perception import aruco
from ..perception.camera import camera_to_body, s1_sign, s1_zero
from ..perception.shelf import ShelfLayout, _pick_pose, camera_from_config, load_config
from ..task.executor import scaled_camera

GRIPPER = "4"


# ---------------------------------------------------------------- 카메라
class ImageCamera(object):
    """사진 파일들을 차례로(끝나면 처음부터)."""

    def __init__(self, pattern):
        self.files = sorted(glob.glob(pattern))
        if not self.files:
            raise RuntimeError(u"사진이 없어요: " + pattern)
        self.i = 0

    def read(self):
        f = self.files[self.i % len(self.files)]
        self.i += 1
        return cv2.imread(f)

    def close(self):
        pass


def open_cam(a, cfg):
    if a.camera.startswith("image:"):
        return ImageCamera(a.camera[len("image:"):])
    from ..hw import open_camera
    c = dict(cfg["camera"])
    if not a.drive_res:
        c["width"], c["height"] = c.get("capture_width", 1280), c.get("capture_height", 720)
    return open_camera(a.camera, c)


# ---------------------------------------------------------------- 인식
def box_obs(marker, layout, cam, R_bc, t_bc, size_override=None):
    """박스 앞면 마커 하나 -> 몸체 좌표 관측 dict. 박스 앞면 가운데에 마커가 붙어 있다고 본다."""
    if marker.id not in layout.objects:
        return None
    name, size, gz = layout.objects[marker.id]
    if size_override:
        size = size_override
    best = _pick_pose(aruco.estimate_pose(marker, layout.marker_size, cam), R_bc, t_bc, t_bc)
    if best is None:
        return None
    _, Rb, pb, nb, err = best
    nh = np.array([nb[0], nb[1], 0.0])
    nh = nh / max(np.linalg.norm(nh), 1e-9)
    ctr = pb - nh * (size[0] / 2.0)                 # 앞면 가운데 -> 박스 가운데(깊이 절반 안쪽)
    bottom = float(pb[2] - size[2] / 2.0)            # 마커가 앞면 높이 가운데 -> 박스 바닥 = 받침 윗면
    return {"id": marker.id, "type": name,
            "face_mm": [float(v) for v in pb],
            "center_mm": [float(ctr[0]), float(ctr[1]), bottom + gz],
            "bottom_z_mm": bottom,
            "yaw_deg": math.degrees(math.atan2(-nh[1], -nh[0])),
            "tilt_deg": math.degrees(math.asin(max(-1.0, min(1.0, nb[2])))),
            "reproj_px": float(err), "side_px": float(marker.side_px)}


def look(cam, n, pcfg, cmodel, angles, layout, out_dir, tag, want_id=None, size_override=None, say=print):
    """n장 보고 마커 ID별 관측 목록 {id: [obs...]}와 장별 기록."""
    for _ in range(3):
        cam.read()                                   # 자세를 바꾼 뒤 버퍼에 남은 프레임 버림
    R_bc, t_bc = camera_to_body(pcfg["robot_geom"], angles)
    per_id, rows = {}, []
    for i in range(n):
        img = cam.read()
        if img is None:
            continue
        cm = scaled_camera(cmodel, (img.shape[1], img.shape[0]))
        t0 = time.time()
        gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        markers = aruco.detect(gray)
        obs = []
        for m in markers:
            if want_id is not None and m.id != want_id:
                continue
            o = box_obs(m, layout, cm, R_bc, t_bc, size_override)
            if o is not None:
                obs.append(o)
                per_id.setdefault(o["id"], []).append(o)
        ms = 1000.0 * (time.time() - t0)
        rows.append({"i": i, "ms": round(ms, 1), "markers": sorted(m.id for m in markers),
                     "boxes": [dict((k, (round(v, 1) if isinstance(v, float) else
                                         ([round(x, 1) for x in v] if isinstance(v, list) else v)))
                                    for k, v in o.items()) for o in obs]})
        if out_dir:
            cv2.imwrite(os.path.join(out_dir, "raw_%s_%02d.png" % (tag, i)), img)
            if i < 3:
                dbg = aruco.draw(img, markers)
                for j, o in enumerate(obs):
                    c = o["center_mm"]
                    cv2.putText(dbg, "id%d x=%.0f y=%.0f z=%.0f yaw=%.0f" % (o["id"], c[0], c[1], c[2], o["yaw_deg"]),
                                (6, 18 + 18 * j), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1, cv2.LINE_AA)
                cv2.imwrite(os.path.join(out_dir, "debug_%s_%02d.png" % (tag, i)), dbg)
    return per_id, rows


def summarize_obs(obs_list):
    """같은 마커 여러 장 -> 중앙값과 흔들림(표준편차)."""
    c = np.array([o["center_mm"] for o in obs_list])
    yaw = np.array([o["yaw_deg"] for o in obs_list])
    return {"id": obs_list[0]["id"], "type": obs_list[0]["type"], "n": len(obs_list),
            "center_mm": [float(v) for v in np.median(c, axis=0)],
            "face_mm": [float(v) for v in np.median(np.array([o["face_mm"] for o in obs_list]), axis=0)],
            "std_mm": [float(v) for v in c.std(axis=0)],
            "yaw_deg": float(np.median(yaw)), "yaw_std_deg": float(yaw.std()),
            "bottom_z_mm": float(np.median([o["bottom_z_mm"] for o in obs_list])),
            "tilt_deg": float(np.median([o["tilt_deg"] for o in obs_list])),
            "side_px": float(np.median([o["side_px"] for o in obs_list])),
            "reproj_px": float(np.median([o["reproj_px"] for o in obs_list]))}


# ---------------------------------------------------------------- 팔
def ik(x, y, la=90.0, lb=160.0):
    """2번 축 기준 평면 좌표(X 앞, Y 위, mm) -> {"2": 도, "3": 도}(agv.arm.move 각도, 방향 1). 안 닿으면 None.

    Waveshare TTLServo.xyInput(x, y) -> planeLinkageReverse([90,160], 0, ..., [x, -y])의 x > 0 분기와 같다.
    거기서 2번은 servoAngleCtrl(2, A + 90, 1), 3번은 servoAngleCtrl(3, -B, -1)이므로 방향 1로는 3번 = B.
    """
    gx, gy = float(x), -float(y)
    if gx <= 0:
        return None
    d = math.hypot(gx, gy)
    if not (lb - la + 1e-6 <= d <= la + lb - 1e-6):
        return None
    angle_a = math.degrees(math.acos((la * la + d * d - lb * lb) / (2 * la * d)))
    a = math.degrees(math.atan(gy / gx)) - angle_a
    b = math.degrees(math.acos((la * la + lb * lb - d * d) / (2 * la * lb))) - 90.0
    return {"2": a + 90.0, "3": b}


def arm_plan(target, yaw_deg, pcfg, tcp_dx=0.0, tcp_dz=0.0, tcp_dy=0.0):
    """몸체 좌표 집을 점 -> 1번 각도와 2번 축 기준 평면 (X, Y), 범위 점검.

    tcp_dy: 그리퍼 두 손가락 사이 가운데가 팔 선(1번 각도 방향)에서 옆으로 벗어난 거리(왼쪽 +).
    그만큼 1번을 반대로 더 돌려서 손가락 사이 가운데가 물체에 오게 한다."""
    g, arm = pcfg["robot_geom"], pcfg["arm"]
    s1x = float(g["s1_axis_x_mm"])
    s2dx = float(g.get("s2_axis_x_from_s1_mm", 0.0))
    s2z = float(g["s2_axis_z_mm"])
    dx, dy = target[0] - s1x, target[1]
    r = math.hypot(dx, dy)
    side = max(-0.9, min(0.9, -tcp_dy / max(r, 1.0)))
    pan = math.degrees(math.atan2(dy, dx) + math.asin(side))
    X = math.sqrt(max(r * r - tcp_dy * tcp_dy, 1.0)) - s2dx - tcp_dx
    Y = target[2] - s2z - tcp_dz
    xr, yr = arm["grip_x_range_mm"], arm["grip_y_range_mm"]
    guard = float(arm.get("grip_y_camera_guard_mm", -50.0))
    pr = arm.get("pan_range_deg", [-80.0, 80.0])
    servo1 = s1_zero(g) + s1_sign(g) * pan            # 1번 서보에 보낼 각도(JETANK는 + 가 오른쪽, 영점 보정)
    problems = []
    if not (xr[0] <= X <= xr[1]):
        problems.append(u"앞뒤 X=%.0fmm가 팔 범위 %.0f~%.0f 밖(%s)" % (
            X, xr[0], xr[1], u"너무 가까움: 물체를 더 앞으로" if X < xr[0] else u"너무 멂: 물체를 더 가까이"))
    if Y < guard:
        problems.append(u"높이 Y=%.0fmm가 카메라 보호선 %.0f 아래(받침을 %.0fmm 이상 높임)" % (Y, guard, guard - Y))
    elif not (yr[0] <= Y <= yr[1]):
        problems.append(u"높이 Y=%.0fmm가 팔 범위 %.0f~%.0f 밖" % (Y, yr[0], yr[1]))
    if not (pr[0] <= servo1 <= pr[1]):
        problems.append(u"1번 %.0f도가 범위 밖" % servo1)
    rel = None
    if yaw_deg is not None:
        rel = (yaw_deg - pan + 180.0) % 360.0 - 180.0
        if abs(rel) > 15.0:
            problems.append(u"물체가 팔 방향에서 %.0f도 돌아가 있음(손목이 없어 비스듬히 잡게 됨: 앞면을 로봇 쪽으로)" % rel)
    if ik(X, Y, arm["link_a_mm"], arm["link_b_mm"]) is None:
        problems.append(u"역기구학 해 없음")
    return {"pan_deg": pan, "servo1_deg": servo1, "X_mm": X, "Y_mm": Y, "yaw_rel_deg": rel, "problems": problems}


class Arm(object):
    """agv.arm 위의 얇은 층. dry=True면 서보를 안 움직이고 보낼 각도만 출력."""

    def __init__(self, pcfg, dry=False, speed=120, say=print):
        self.dry, self.speed, self.say = dry, speed, say
        a = pcfg["arm"]
        self.la, self.lb = float(a["link_a_mm"]), float(a["link_b_mm"])
        self.open_deg = float(a.get("gripper_open_deg", 0.0))
        self.close_deg = float(a.get("gripper_close_deg", -90.0))
        self.m = None
        if not dry:
            from .. import arm as arm_mod
            self.m = arm_mod
        self.log = []

    def move(self, pose, settle=1.0, speed=None, tol=2.0, timeout=8.0):
        """보내고, 그 각도에 실제로 닿을 때까지 기다린다(4번 그리퍼는 물체에 막히므로 기다리지 않음).

        서보 속도는 원시 위치/초라서(120이면 약 25도/초) 큰 각도는 고정 시간 안에 다 못 간다.
        예: 주행 자세 5번 +38도 -> 관측 -25도는 2.5초. 덜 간 채로 각도를 읽으면 카메라 -> 몸체 변환이
        틀려 높이가 크게 틀리고 세로 마커가 기울어 보인다(실물에서 받침 140mm가 44~65mm, 기울기 +29도).
        반환: 마지막으로 읽은 각도(dry면 None)."""
        self.log.append(dict(pose))
        self.say(u"    서보 %s" % u", ".join(u"%s번 %+.1f" % (k, v) for k, v in sorted(pose.items())))
        if self.dry:
            return None
        self.m.move(pose, speed=speed or self.speed, settle_s=0.0)
        ids = tuple(k for k, v in sorted(pose.items()) if v is not None and k != GRIPPER)
        now = {}
        t_end = time.time() + timeout
        while ids:
            now = self.m.read_pose(ids)
            if all(now.get(k) is not None and abs(now[k] - pose[k]) <= tol for k in ids):
                break
            if time.time() > t_end:
                self.say(u"    [주의] %.0f초 안에 목표 각도에 못 갔어요: %s (서보가 걸렸거나 전원 약함)" % (
                    timeout, u", ".join(u"%s번 %s" % (k, u"?" if now.get(k) is None else u"%+.1f" % now[k])
                                        for k in ids)))
                break
            time.sleep(0.05)
        time.sleep(max(settle, 0.3) if ids else settle)     # 멈춘 뒤 흔들림이 가라앉게
        return now

    def xy(self, X, Y, settle=1.0, speed=None):
        ang = ik(X, Y, self.la, self.lb)
        if ang is None:
            raise RuntimeError(u"팔이 (%.0f, %.0f)에 안 닿아요" % (X, Y))
        self.say(u"  그리퍼 -> 앞 %.0fmm, 높이 %+.0fmm (2번 축 기준)" % (X, Y))
        self.move(ang, settle, speed)

    def read(self, ids):
        if self.dry:
            return dict((k, None) for k in ids)
        return self.m.read_pose(ids)

    def hold(self, sid):
        """지금 자리에서 멈춰 잡기(계속 밀어 서보가 뜨거워지지 않게)."""
        if self.dry:
            return None
        now = self.m.read_pose((sid,)).get(sid)
        if now is not None:
            self.m.move({sid: now}, speed=self.speed, settle_s=0.1)
        return now

    def stop_all(self):
        if self.dry:
            return
        for sid in ("1", "2", "3", "4", "5"):
            try:
                self.hold(sid)
            except Exception:
                pass


# ---------------------------------------------------------------- 출력
def say_box(s, plan, say=print):
    c, sd = s["center_mm"], s["std_mm"]
    say(u"  물체 id %d(%s): %d장" % (s["id"], s["type"], s["n"]))
    say(u"    박스 가운데(집을 점): 앞 %.0fmm, 왼쪽 %+.0fmm, 높이 %.0fmm  (흔들림 ±%.1f/%.1f/%.1fmm)" % (
        c[0], c[1], c[2], sd[0], sd[1], sd[2]))
    f = s["face_mm"]
    say(u"    마커 가운데(박스 앞면): 앞 %.0fmm, 왼쪽 %+.0fmm, 높이 %.0fmm  <- 줄자로 잴 값(차체 회전 중심 = 궤도 가운데 기준)" % (
        f[0], f[1], f[2]))
    say(u"    받침 윗면 높이(박스 바닥): %.0fmm,  방향 %+.1f도(±%.1f),  마커 기울기 %+.1f도,  마커 한 변 %.0fpx" % (
        s["bottom_z_mm"], s["yaw_deg"], s["yaw_std_deg"], s["tilt_deg"], s["side_px"]))
    say(u"    팔: 1번 %+.1f도(%s), 2번 축 기준 앞 %.0fmm, 높이 %+.0fmm" % (
        plan["servo1_deg"], u"왼쪽으로" if plan["pan_deg"] > 0.5 else (u"오른쪽으로" if plan["pan_deg"] < -0.5 else u"정면"),
        plan["X_mm"], plan["Y_mm"]))
    if plan["problems"]:
        for p in plan["problems"]:
            say(u"    [못 집음] " + p)
    else:
        say(u"    팔 범위 안: 집을 수 있어요")


def best_box(per_id, n_frames, want_id=None):
    if not per_id:
        return None
    if want_id is not None:
        return summarize_obs(per_id[want_id]) if want_id in per_id else None
    i = max(per_id, key=lambda k: len(per_id[k]))
    return summarize_obs(per_id[i])


def confirm(a, msg):
    if a.yes or a.dry_run:
        return True
    try:
        r = input(msg + u" [엔터=진행, q=취소] ")
    except EOFError:
        return False
    return r.strip().lower() not in ("q", "n", "no")


# ---------------------------------------------------------------- 명령
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_config_args(ap)
    ap.add_argument("cmd", choices=["look", "reach", "grip"])
    ap.add_argument("--camera", default="gst", help="gst | jetbot | video:<경로> | image:<사진 경로 패턴>")
    ap.add_argument("--drive-res", action="store_true",
                    help="주행 프레임 크기(320x240)로. 기본은 캡처 해상도(1280x720): 마커가 작으면 꼭짓점 1px 오차로 "
                         "기울기·높이가 크게 흔들려서 마커 인식은 원본 해상도로 한다(설계 문서 처리 파이프라인 2번)")
    ap.add_argument("--full", action="store_true", help=argparse.SUPPRESS)   # 예전 옵션(이제 기본)
    ap.add_argument("--frames", type=int, default=10)
    ap.add_argument("--id", type=int, default=None, help="이 마커 ID만(기본: 가장 많이 보인 물체)")
    ap.add_argument("--tilt", type=float, default=None, help="5번(카메라 상하). 기본 perception.json observe_pose")
    ap.add_argument("--pan", type=float, default=None, help="1번(받침 좌우). 기본 observe_pose")
    ap.add_argument("--tilt-offset", type=float, default=None,
                    help="5번 영점 보정(도). 카메라가 명령보다 위를 보면 -. 기본 perception.json robot_geom.tilt_offset_deg")
    ap.add_argument("--camera-x", type=float, default=None,
                    help="1번 축에서 카메라 렌즈까지 앞쪽 거리(mm). 기본 perception.json robot_geom.camera_x_from_s1_mm")
    ap.add_argument("--camera-z", type=float, default=None,
                    help="카메라 렌즈 높이(mm, 관측 자세에서). 기본 perception.json robot_geom.camera_z_mm")
    ap.add_argument("--marker-mm", type=float, default=None, help="마커 한 변(검은 테두리 바깥) 실측값")
    ap.add_argument("--box-mm", default=None, help="물체 크기 '깊이,너비,높이' 실측값(예: 40,40,40)")
    ap.add_argument("--grip-z", type=float, default=None, help="물체 바닥에서 잡을 높이 mm(기본 config grip_z_mm)")
    ap.add_argument("--target", default=None, help="reach: 인식 없이 이 몸체 좌표 'x,y,z'로")
    ap.add_argument("--dz", type=float, default=30.0, help="reach: 집을 점보다 이만큼 위로(기본 30mm)")
    ap.add_argument("--tcp-dx", type=float, default=None, help="그리퍼 보정: 실제 잡히는 점이 목표보다 앞이면 +")
    ap.add_argument("--tcp-dz", type=float, default=None, help="그리퍼 보정: 실제 잡히는 점이 목표보다 위면 +")
    ap.add_argument("--tcp-dy", type=float, default=None,
                    help="그리퍼 보정: 두 손가락 사이 가운데가 팔 선보다 로봇 왼쪽이면 +, 오른쪽이면 -(mm)")
    ap.add_argument("--approach", type=float, default=40.0, help="grip: 목표 이만큼 뒤에서 접근(mm)")
    ap.add_argument("--lift", type=float, default=40.0, help="grip: 집은 뒤 들어 올릴 높이(mm)")
    ap.add_argument("--hold-s", type=float, default=2.0, help="grip: 들고 버틸 시간(초)")
    ap.add_argument("--close-s", type=float, default=1.0, help="grip: 닫힘 쪽으로 보내고 기다릴 시간(초)")
    ap.add_argument("--squeeze", type=float, default=5.0, help="grip: 멈춘 자리에서 이만큼 더 조임(도)")
    ap.add_argument("--miss-tol", type=float, default=10.0, help="grip: 닫힘 끝에서 이 각도 안이면 헛잡음")
    ap.add_argument("--no-place", action="store_true", help="grip: 집은 뒤 내려놓지 않고 든 채로 끝냄")
    ap.add_argument("--speed", type=int, default=120, help="서보 속도(agv.arm.move speed)")
    ap.add_argument("--no-arm", action="store_true", help="서보를 건드리지 않음(사진 재생, 손으로 맞춘 자세)")
    ap.add_argument("--enable-arm", action="store_true", help="reach·grip에서 팔(2·3·4번)을 실제로 움직임")
    ap.add_argument("--dry-run", action="store_true", help="계산만, 서보를 하나도 안 움직임(--no-arm과 같음)")
    ap.add_argument("--yes", action="store_true", help="움직이기 전에 묻지 않음")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)

    res = settings_from_args(ap, a)
    cfg, rid = res.cfg, res.robot
    pcfg = load_config(robot=rid)
    if a.marker_mm:
        pcfg["markers"]["size_mm"] = a.marker_mm
    if a.tilt_offset is not None:
        pcfg["robot_geom"]["tilt_offset_deg"] = a.tilt_offset
    if a.camera_x is not None:
        pcfg["robot_geom"]["camera_x_from_s1_mm"] = a.camera_x
    if a.camera_z is not None:
        pcfg["robot_geom"]["camera_z_mm"] = a.camera_z
    layout = ShelfLayout(pcfg)
    size_override = [float(v) for v in a.box_mm.split(",")] if a.box_mm else None
    if a.grip_z is not None:
        for k, (name, size, gz) in list(layout.objects.items()):
            layout.objects[k] = (name, size, a.grip_z)
    tcp = pcfg["arm"].get("tcp_offset_mm") or [0.0, 0.0]
    tcp_dx = a.tcp_dx if a.tcp_dx is not None else float(tcp[0])
    tcp_dz = a.tcp_dz if a.tcp_dz is not None else float(tcp[1])
    tcp_dy = a.tcp_dy if a.tcp_dy is not None else float(tcp[2] if len(tcp) > 2 else 0.0)
    cmodel = camera_from_config(pcfg, rid)

    obs_pose = dict((str(k), float(v)) for k, v in pcfg["observe_pose"]["servo_angles"].items())
    if a.tilt is not None:
        obs_pose["5"] = a.tilt
    if a.pan is not None:
        obs_pose["1"] = a.pan
    out = a.out or os.path.join(ROOT, "data", "benchgrip", time.strftime("%Y%m%d-%H%M%S"))
    if not os.path.isdir(out):
        os.makedirs(out)

    use_servo = not (a.no_arm or a.dry_run)         # 1·5번 관측 자세(shelfcheck와 같음)
    move_arm = use_servo and a.enable_arm             # 2·3·4번(팔 뻗기·집기)
    if a.cmd != "look" and not move_arm:
        a.dry_run = True                              # 묻지 않고 계산만
    arm = Arm(pcfg, dry=not move_arm, speed=a.speed)
    obs_arm = Arm(pcfg, dry=not use_servo, speed=a.speed)
    drive = None
    if use_servo:
        from .. import arm as arm_mod
        drive = arm_mod.saved_pose(cfg)
        if not drive:
            print(u"[주의] 저장한 주행 자세(arm.servo_angles)를 못 읽었어요(로봇 %s, 설정 %s). "
                  u"`python3 -m agv.tools.robotcfg show`로 어느 파일을 읽는지 확인하세요." % (rid, res.write_path))
            if move_arm:
                print(u"  팔을 뻗었다가 돌아올 자세가 없어서 reach·grip은 하지 않아요. camtool arm으로 저장하세요.")
                return 2
            print(u"  1·5번만 관측 자세로 움직이고, 끝나도 되돌리지 않아요.")

    report = {"robot": rid, "cmd": a.cmd, "marker_mm": layout.marker_size, "tcp_offset_mm": [tcp_dx, tcp_dz, tcp_dy],
              "observe_pose": obs_pose}
    print(u"로봇 %s, 명령 %s, 마커 한 변 %.1fmm, 그리퍼 보정 앞 %+.0f 위 %+.0f 왼쪽 %+.0fmm%s" % (
        rid, a.cmd, layout.marker_size, tcp_dx, tcp_dz, tcp_dy,
        u"" if (move_arm or a.cmd == "look") else u" (계산만: 팔을 움직이려면 --enable-arm)"))

    cam = None
    finished = False
    interrupted = False
    try:
        # ---------- 목표 정하기
        target, box = None, None
        if a.cmd == "reach" and a.target:
            target = [float(v) for v in a.target.split(",")]
            yaw = None
        else:
            cam = open_cam(a, cfg)
            pose = dict(drive or {})
            pose.update(obs_pose)
            if use_servo:
                print(u"관측 자세로: 1번 %+.0f, 5번 %+.0f" % (obs_pose.get("1", 0), obs_pose.get("5", 0)))
                obs_arm.move(pose, settle=1.5)
                now = obs_arm.read(("1", "5"))
                ang = now if all(now.get(k) is not None for k in ("1", "5")) else obs_pose
            else:
                ang = obs_pose
            per_id, rows = look(cam, a.frames, pcfg, cmodel, ang, layout, out, "before", a.id, size_override)
            report["before"] = {"angles": ang, "frames": rows}
            if use_servo:
                after = obs_arm.read(("1", "5"))
                moved = [k for k in ("1", "5") if after.get(k) is not None and ang.get(k) is not None
                         and abs(after[k] - ang[k]) > 2.0]
                report["before"]["angles_after"] = after
                if moved:
                    print(u"  [주의] 찍는 동안 카메라 각도가 바뀌었어요(%s). 결과를 믿지 마세요." % u", ".join(
                        u"%s번 %+.1f -> %+.1f" % (k, ang[k], after[k]) for k in moved))
            print(u"  계산에 쓴 카메라 각도: 1번 %+.1f, 5번 %+.1f" % (ang.get("1", 0.0), ang.get("5", 0.0)))
            ids = sorted(set(i for r in rows for i in r["markers"]))
            print(u"[보기] %d장, 본 마커 ID: %s, 판정 %.0fms(평균)" % (
                len(rows), ids or u"없음", np.mean([r["ms"] for r in rows]) if rows else 0))
            box = best_box(per_id, len(rows), a.id)
            if box is None:
                print(u"  물체 마커를 못 찾았어요. debug_*.png에 마커가 보이는지, 물체 마커 ID가 perception.json "
                      u"objects(30~33)에 있는지, --tilt를 바꿔 보세요.")
                return 1
            target, yaw = box["center_mm"], box["yaw_deg"]
            if box["n"] < max(3, len(rows) // 2):
                print(u"  [주의] %d장 중 %d장에서만 보였어요(조명·각도 확인)" % (len(rows), box["n"]))

        plan = arm_plan(target, yaw, pcfg, tcp_dx, tcp_dz, tcp_dy)
        report["box"], report["plan"] = box, plan
        if box:
            say_box(box, plan)
            off = float(pcfg["robot_geom"].get("tilt_offset_deg", 0.0))
            if abs(box["tilt_deg"]) > 5.0 and box["n"] >= 3:
                print(u"  [주의] 마커가 %+.0f도 기울어 보여요. 박스 앞면이 세로면 카메라 각도 계산이 틀린 거예요"
                      u"(높이·앞뒤가 같이 틀림). 위 '계산에 쓴 카메라 각도'가 실제와 같은지 먼저 보고, 같으면 "
                      u"5번 영점 문제라 --tilt-offset %+.0f로 다시 보고, 높이가 줄자와 맞으면 로봇 "
                      u"perception.json의 robot_geom.tilt_offset_deg에 적으세요." % (box["tilt_deg"], off - box["tilt_deg"]))
            if max(box["std_mm"]) > 3.0:
                print(u"  [주의] 위치가 3mm 넘게 흔들려요. 이 값으로 집으면 빗나갈 수 있어요.")
        else:
            print(u"  목표(직접 줌): 앞 %.0f, 왼쪽 %+.0f, 높이 %.0fmm -> 1번 %+.1f도, 앞 %.0f, 높이 %+.0f" % (
                target[0], target[1], target[2], plan["servo1_deg"], plan["X_mm"], plan["Y_mm"]))
        if a.cmd == "look":
            finished = True
            return 0
        if plan["problems"] and a.cmd == "grip":
            print(u"팔 범위 밖이라 집지 않아요.")
            return 1

        X, Y, pan = plan["X_mm"], plan["Y_mm"], plan["servo1_deg"]     # pan: 1번 서보 각도
        A = a.approach
        xmin = pcfg["arm"]["grip_x_range_mm"][0]
        if X - A < xmin:
            print(u"  [주의] 접근점(앞 %.0fmm)이 Waveshare 예제 범위(%.0fmm)보다 몸 쪽이에요. 처음엔 --speed 60으로 "
                  u"지켜보고, 팔이 몸체·카메라에 가까우면 --approach를 줄이세요." % (X - A, xmin))
        guard = float(pcfg["arm"].get("grip_y_camera_guard_mm", -50.0))

        # ---------- reach: 물체 없이 팔만
        if a.cmd == "reach":
            Yr = max(Y + a.dz, guard)
            if not confirm(a, u"\n물체를 치웠나요? 그리퍼를 1번 %+.0f도, 앞 %.0f, 높이 %+.0fmm로 보냅니다." % (pan, X, Yr)):
                return 1
            arm.move({GRIPPER: arm.open_deg}, settle=0.5)
            arm.xy(X - A, max(Y, guard) + 40.0)
            arm.move({"1": pan})
            arm.xy(X, Yr, settle=1.5)
            print(u"\n지금 그리퍼 두 손가락 사이 가운데가 몸체 좌표 앞 %.0f, 왼쪽 %+.0f, 높이 %.0fmm(목표 %s)에 있어야 해요." % (
                target[0], target[1], target[2] + a.dz, u"+%.0fmm 위" % a.dz if a.dz else u"그대로"))
            print(u"자로 재서 실제 점이 목표보다 앞이면 그 차이를 --tcp-dx(+), 위면 --tcp-dz(+), 로봇 왼쪽이면 "
                  u"--tcp-dy(+)에 더해 다시 하세요.")
            if not a.yes and not a.dry_run:
                try:
                    input(u"다 쟀으면 엔터(주행 자세로 돌아감) ")
                except EOFError:
                    pass
            arm.xy(X - A, max(Y, guard) + 40.0)
            finished = True
            return 0

        # ---------- grip
        if not confirm(a, u"\n집기 시작: 1번 %+.0f도, 앞 %.0f, 높이 %+.0fmm(2번 축 기준). 손을 로봇 옆에 두세요." % (pan, X, Y)):
            return 1
        steps = []
        t0 = time.time()

        def step(name, **kw):
            steps.append(dict(kw, step=name, t=round(time.time() - t0, 2)))
            print(u"[%s] %s" % (name, u" ".join(u"%s=%s" % (k, v) for k, v in sorted(kw.items())) if kw else u""))

        arm.move({GRIPPER: arm.open_deg}, settle=0.6)
        step(u"열기")
        arm.xy(X - A, Y + 40.0)                       # 위·뒤로 먼저(물체 위로 휘둘러 치지 않게)
        arm.move({"1": pan})
        step(u"뒤 위", X=round(X - A), Y=round(Y + 40))
        arm.xy(X - A, Y, speed=80)
        step(u"뒤", X=round(X - A), Y=round(Y))
        arm.xy(X, Y, speed=60, settle=1.2)
        step(u"밀어 넣기", X=round(X), Y=round(Y))

        arm.move({GRIPPER: arm.close_deg}, settle=a.close_s, speed=150)
        g = arm.hold(GRIPPER)
        missed = g is not None and abs(g - arm.close_deg) <= a.miss_tol
        if g is not None and not missed and a.squeeze:
            arm.move({GRIPPER: g + (a.squeeze if arm.close_deg > g else -a.squeeze)}, settle=0.3, speed=60)
        step(u"닫기", gripper_deg=g, missed=missed)
        if missed:
            print(u"  그리퍼가 닫힘 끝(%+.0f도)까지 닫혔어요 = 헛잡음. 위치가 빗나갔거나 물체가 너무 작음." % g)

        arm.xy(X - 10.0, Y + a.lift, speed=60, settle=0.5)
        step(u"들기", lift_mm=a.lift)
        time.sleep(a.hold_s)
        g2 = arm.read((GRIPPER,)).get(GRIPPER)
        slipped = (g is not None and g2 is not None and not missed
                   and abs(g2 - arm.close_deg) < abs(g - arm.close_deg) - 8.0)
        step(u"버티기", seconds=a.hold_s, gripper_deg=g2, slipped=slipped)

        if arm.dry:
            report["result"] = {"dry_run": True}
            report["steps"] = steps
            print(u"\n계산만 했어요(팔 안 움직임). 실제로 집으려면 --enable-arm")
            finished = True
            return 0

        # 다시 보기: 받침 위 원래 자리에 마커가 남아 있으면 실패
        verdict = None
        if cam is not None:
            ang2 = dict(ang, **{"1": pan})
            if move_arm:
                now = arm.read(("1", "5"))
                if all(now.get(k) is not None for k in ("1", "5")):
                    ang2 = now
            per2, rows2 = look(cam, max(3, a.frames // 2), pcfg, cmodel, ang2, layout, out, "after",
                               box["id"], size_override)
            report["after"] = {"angles": ang2, "frames": rows2}
            if box["id"] in per2:
                s2 = summarize_obs(per2[box["id"]])
                dz = s2["bottom_z_mm"] - box["bottom_z_mm"]
                dxy = math.hypot(s2["center_mm"][0] - target[0], s2["center_mm"][1] - target[1])
                verdict = "lifted" if dz > a.lift * 0.5 else ("still_there" if dxy < 25.0 else "moved")
                step(u"다시 보기", seen=s2["n"], dz_mm=round(dz), dxy_mm=round(dxy), result=verdict)
            else:
                verdict = "not_seen"
                step(u"다시 보기", seen=0, result=verdict)

        ok = (not missed) and (not slipped) and verdict in (None, "lifted", "not_seen")
        report["result"] = {"ok": ok, "missed": missed, "slipped": slipped, "after_view": verdict,
                            "gripper_closed_deg": g, "gripper_after_hold_deg": g2}
        print(u"\n결과: %s  (헛잡음 %s, 미끄러짐 %s, 다시 보기 %s, 그리퍼 멈춘 각도 %s도)" % (
            u"성공" if ok else u"실패", missed, slipped, verdict, g))
        if verdict == "not_seen" and not missed:
            print(u"  다시 볼 때 마커가 안 보였어요(그리퍼·물체가 가렸거나 시야 밖). 그리퍼가 안 닫혀 끝났으니 잡은 것으로 봐요."
                  u" 눈으로도 확인하세요.")

        if not a.no_place:
            arm.xy(X, Y + 5.0, speed=60, settle=1.0)
            arm.move({GRIPPER: arm.open_deg}, settle=0.6)
            step(u"내려놓기")
            arm.xy(X - A, Y, speed=60)
            arm.xy(X - A, Y + 40.0)
            step(u"빼기")
        finished = True
        report["steps"] = steps
        return 0 if ok else 1
    except KeyboardInterrupt:
        interrupted = True
        print(u"\n멈춤: 서보를 지금 자리에서 세웠어요. 물체를 손으로 받치고 camtool arm으로 주행 자세로 돌리세요.")
        arm.stop_all()
        return 130
    finally:
        if cam is not None:
            cam.close()
        if use_servo and drive and not interrupted:
            if move_arm and finished:
                if not (a.cmd == "grip" and a.no_place):    # 든 채로 끝내라고 했으면 그대로
                    arm.move(dict(drive, **{GRIPPER: arm.open_deg}), settle=0.5)
            elif not move_arm:
                obs_arm.move(drive, settle=0.5)       # 1·5번만 움직였으면 주행 자세로
        report["servo_log"] = obs_arm.log + arm.log
        with io.open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
            f.write(json.dumps(report, ensure_ascii=False, indent=1, default=float) + u"\n")
        print(u"결과 폴더: %s" % out)


if __name__ == "__main__":
    sys.exit(main())
