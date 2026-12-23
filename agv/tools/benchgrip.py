# -*- coding: utf-8 -*-
"""2호기 전용 단독 집기 모의 검사. 합성 영상 또는 저장 사진을 읽어 좌표와 각도만 계산한다.

    python3 -B -m agv.tools.benchgrip grip --robot physical-2 --dry-run
    python3 -B -m agv.tools.benchgrip look --camera "image:raw_*.png" --id 30

도구의 마커 인식 및 역기구학은 feature/bench-grip ed680238을 따른다.
실물 서보·카메라·주행·네트워크 연결은 제공하지 않는다. 실측 선반 프로필과 별개다.
"""
import argparse
import glob
import json
import math
from pathlib import Path
import sys

import cv2
import numpy as np

from .. import robotcfg
from ..perception import aruco
from ..perception.camera import CameraModel, camera_to_body
from ..perception.shelf import ShelfLayout, _pick_pose, load_config
from ..task.executor import scaled_camera


PROFILE = Path(__file__).resolve().parents[1] / "config" / "bench" / "physical-2"


def bench_config(lens=None):
    """Read the archived profile only here. Never replace a working robot's configuration."""
    cfg = robotcfg.merge(load_config(), robotcfg.read_json(PROFILE / "perception.json"))
    # ed680238 put these two values in the common profile. Keep them local to this bench.
    cfg["robot_geom"].update(s1_servo_sign=-1.0, s1_zero_deg=0.0)
    if lens is None:
        lens = robotcfg.read_json(PROFILE / "camera_calib.json")
    camera = CameraModel.from_calib(lens, lens["capture_size"])
    drive = robotcfg.read_json(PROFILE / "explore.json")["arm"]["servo_angles"]
    return cfg, camera, drive


def s1_sign(geom):
    return float(geom["s1_servo_sign"])


def s1_zero(geom):
    return float(geom["s1_zero_deg"])


def bench_transform(geom, angles):
    body = dict(angles)
    body["1"] = s1_sign(geom) * (angles["1"] - s1_zero(geom))
    return camera_to_body(geom, body)


def box_obs(marker, layout, cam, R_bc, t_bc):
    """박스 앞면 마커 하나 -> 몸체 좌표 관측 dict. 박스 앞면 가운데에 마커가 붙어 있다고 본다."""
    if marker.id not in layout.objects:
        return None
    name, size, gz = layout.objects[marker.id]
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


def synthetic_frames(cam, layout, rotation, translation, marker=30):
    """A 40 mm box on a 146 mm stand, as in the team's single-object experiment."""
    from ..perception.scene import Box, finish, render
    cam = scaled_camera(cam, (640, 360))
    box = Box([220, 0, 166], 0., (40, 40, 40), 150., [(marker, 0., 0., layout.marker_size)])
    stand = Box([260, 0, 73], 0., (120, 160, 146), 110.)
    frame = render(cam, rotation, translation, [stand, box], wall_x=500.)
    rng = np.random.RandomState(2)
    for _ in range(3):
        yield finish(frame, rng)


def saved_frames(pattern):
    paths = sorted(glob.glob(pattern))
    if not paths:
        raise ValueError("일치하는 저장 사진이 없습니다.")
    for path in paths:
        if not Path(path).is_file():
            raise ValueError("일반 사진 파일만 지원합니다.")
        frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if frame is None:
            raise ValueError("사진을 읽을 수 없습니다.")
        yield frame


def observe(frames, cam, layout, rotation, translation, marker_id):
    observations = []
    for frame in frames:
        matches = [m for m in aruco.detect(frame) if m.id in layout.objects
                   and (marker_id is None or m.id == marker_id)]
        if len(matches) != 1:
            raise ValueError("사진마다 대상 상품 마커가 정확히 한 개 필요합니다.")
        if observations and observations[0]["id"] != matches[0].id:
            raise ValueError("사진 사이에 대상 상품이 바뀌었습니다.")
        model = scaled_camera(cam, (frame.shape[1], frame.shape[0]))
        box = box_obs(matches[0], layout, model, rotation, translation)
        if box is None:
            raise ValueError("상품 위치를 확인할 수 없습니다.")
        observations.append(box)
    if not observations:
        raise ValueError("사진이 없습니다.")
    return summarize_obs(observations)


def stages(cmd, cfg, plan):
    """Compute nominal poses only. Contact, load and lift feedback are unavailable."""
    arm = cfg["arm"]
    x, y = plan["X_mm"], plan["Y_mm"]
    if cmd == "look" or plan["problems"]:
        return []
    steps = [("open", {"4": arm["gripper_open_deg"]})]

    def waypoint(label, a, b):
        xy = ik(a, b, arm["link_a_mm"], arm["link_b_mm"])
        if (xy is None or not arm["grip_x_range_mm"][0] <= a <= arm["grip_x_range_mm"][1]
                or not max(arm["grip_y_camera_guard_mm"], arm["grip_y_range_mm"][0])
                <= b <= arm["grip_y_range_mm"][1]):
            raise ValueError("접근 또는 들기 지점이 팔 범위 밖입니다.")
        steps.append((label, xy))

    waypoint("clearance", x - 40, y + 40)
    steps.append(("pan", {"1": plan["servo1_deg"]}))
    if cmd == "reach":
        waypoint("reach", x, y + 30)
    else:
        waypoint("approach", x - 40, y)
        waypoint("insert", x, y)
        steps.append(("close_limit", {"4": arm["gripper_close_deg"]}))
        waypoint("lift", x - 10, y + 40)
        waypoint("lower", x, y + 5)
        steps.append(("release", {"4": arm["gripper_open_deg"]}))
        waypoint("withdraw", x - 40, y)
    waypoint("clearance", x - 40, y + 40)
    return [{"stage": name, "degrees": angles} for name, angles in steps]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("cmd", choices=("look", "reach", "grip"), nargs="?", default="grip")
    parser.add_argument("--robot", choices=("physical-2",), default="physical-2")
    parser.add_argument("--dry-run", "--no-arm", action="store_true", help="항상 모의 검사만 수행합니다.")
    parser.add_argument("--camera", default="synthetic", help="synthetic 또는 image:<저장 사진 경로 패턴>")
    parser.add_argument("--id", type=int, choices=range(30, 34), help="대상 상품 마커 번호")
    parser.add_argument("--pan", type=float, help="촬영 시 1번 서보 각도")
    parser.add_argument("--tilt", type=float, help="촬영 시 5번 서보 각도")
    args = parser.parse_args(argv)
    if args.camera != "synthetic" and not args.camera.startswith("image:"):
        parser.error("합성 영상과 저장 사진만 지원합니다.")
    cfg, cam, drive = bench_config()
    layout = ShelfLayout(cfg)
    angles = dict(cfg["observe_pose"]["servo_angles"])
    for key, value in (("1", args.pan), ("5", args.tilt)):
        if value is not None:
            if not math.isfinite(value):
                parser.error("촬영 각도를 확인하세요.")
            angles[key] = value
    rotation, translation = bench_transform(cfg["robot_geom"], angles)
    synthetic = args.camera == "synthetic"
    try:
        frames = (synthetic_frames(cam, layout, rotation, translation, args.id or 30)
                  if synthetic else saved_frames(args.camera[6:]))
        box = observe(frames, cam, layout, rotation, translation, args.id)
        tcp = cfg["arm"]["tcp_offset_mm"]
        plan = arm_plan(box["center_mm"], box["yaw_deg"], cfg, *tcp)
        if max(box["std_mm"]) > 3.0:
            plan["problems"].append("사진 간 위치 표준편차가 3mm를 넘습니다.")
        steps = stages(args.cmd, cfg, plan)
        report = dict(robot=args.robot, cmd=args.cmd, dry_run=True, hardware_commands=0,
                      source="synthetic" if synthetic else "saved_images", observe_pose=angles,
                      archived_drive_pose=drive, box=box, plan=plan, stages=steps,
                      physical_grip_verified=False)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if plan["problems"] else 0
    except (ValueError, OSError, cv2.error) as exc:
        print("모의 검사 중단 ·", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
