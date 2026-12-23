# -*- coding: utf-8 -*-
"""2호기 빈 차 주행. check는 파일만 읽는다. 현장 절차는 agv/DRIVE_02.md 참고."""
import argparse
import math
import os
import sys

from .. import arm, robotcfg
from ..link import map_ref_of, settings_from
from ..nav import NavMap
from ..spur_start import Inward

ROBOT = "physical-2"
MAP = os.path.join(os.path.dirname(robotcfg.HERE), "maps", "mat_ssafy_v3.json")
STARTS = tuple("D%02d" % i for i in range(1, 9))
HOST, PORT = "127.0.0.1", 28959
CAMERA_AXES = ("1", "5")


def finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def positive(value):
    return finite(value) and value > 0


def check_identity(required):
    # --robot은 기체의 ID 파일과 환경변수보다 우선하므로 두 출처를 먼저 검사한다.
    local = robotcfg._read_id_file()
    effective, _ = robotcfg.robot_id()
    if local not in (None, ROBOT) or effective not in (None, ROBOT):
        raise ValueError("agv/config/robot_id 또는 AGV_ROBOT_ID가 physical-2와 다릅니다.")
    if required and local != ROBOT:
        raise ValueError("2호기의 agv/config/robot_id를 먼저 확인하세요.")
    return local


def read_profile():
    profile = robotcfg.read_json(robotcfg.robot_config_path(ROBOT))
    # 초기 현장 파일에는 arm만 있다. ID가 있으면 폴더 이름과 일치해야 한다.
    if profile.get("robot", {}).get("id", ROBOT) != ROBOT:
        raise ValueError("2호기 전용 주행 설정과 로봇 ID가 다릅니다.")
    return profile


def camera_pose():
    pose = arm.read_pose(CAMERA_AXES)
    if not all(finite(pose.get(k)) for k in CAMERA_AXES):
        raise ValueError("카메라 자세 1·5번을 모두 읽을 수 없습니다.")
    return pose


def calibrate(a):
    """실제 거리·속도와 측정 시점의 카메라 자세만 기록한다. 모터·서보 명령은 없다."""
    check_identity(True)
    profile = read_profile()
    if not positive(a.ctrl_mm) or not positive(a.patch_mm):
        raise ValueError("선과 패치 판정 거리(mm)는 양수여야 합니다.")
    if (a.speed_mm_s is None and a.patch_length_mm is None) or any(
            not positive(v) for v in (a.speed_mm_s, a.patch_length_mm) if v is not None):
        raise ValueError("실측 속도(mm/s) 또는 패치 진행 방향 길이(mm)를 입력하세요.")
    pose = camera_pose()

    def put(user):
        if user != profile:
            raise ValueError("저장 중 설정이 바뀌었습니다. 다시 확인하세요.")
        user.setdefault("robot", {})["id"] = ROBOT
        user.setdefault("arm", {})["drive_measured_deg"] = pose
        user.setdefault("geom", {}).update(ctrl_ahead_mm=a.ctrl_mm, patch_ahead_mm=a.patch_mm)
        if a.speed_mm_s is not None:
            user["robot"]["speed_mm_s"] = a.speed_mm_s
        if a.patch_length_mm is not None:
            user.setdefault("patch", {})["length_mm"] = a.patch_length_mm

    path = robotcfg.robot_config_path(ROBOT)
    backup = robotcfg.update(path, put, ROBOT)
    print("2호기 주행 보정 저장  %s (백업 %s)" % (path, backup))
    print("측정 자세  %s" % arm.fmt(pose))
    return 0


def measurements(profile):
    # resolve()로 합쳐진 공통 초기값을 2호기 실측값으로 간주하지 않는다.
    geom = profile.get("geom", {})
    saved = profile.get("arm", {})
    pose = saved.get("drive_measured_deg", saved.get("servo_angles")) or {}
    missing = ["geom." + k for k in ("ctrl_ahead_mm", "patch_ahead_mm")
               if not positive(geom.get(k))]
    if not positive(profile.get("robot", {}).get("speed_mm_s")) and not positive(
            profile.get("patch", {}).get("length_mm")):
        missing.append("robot.speed_mm_s 또는 patch.length_mm")
    if not all(finite(pose.get(k)) for k in CAMERA_AXES):
        missing.append("카메라 자세 1·5번")
    return pose, missing


def check_profile(start, live):
    profile = read_profile()
    settings = robotcfg.resolve(robot=ROBOT)
    cfg = settings.cfg
    lens = robotcfg.read_json(settings.calib_path)
    cam = cfg["camera"]
    if (lens["capture_size"] != [cam["capture_width"], cam["capture_height"]]
            or lens["runtime_size"] != [cam["width"], cam["height"]]
            or any(lens["camera"][k] != cam.get(k, 0) for k in ("sensor_id", "flip"))):
        raise ValueError("2호기 렌즈 보정과 카메라 설정이 다릅니다.")
    rob, geom, follow = cfg["robot"], cfg["geom"], cfg["follow"]
    for value in (rob["speed_mm_s"], geom["ctrl_ahead_mm"], geom["patch_ahead_mm"],
                  follow["base_speed"], follow["max_cmd"], follow["lost_timeout_s"]):
        if not positive(value):
            raise ValueError("속도·거리·선 이탈 설정은 유한한 양수여야 합니다.")
    length = cfg["patch"].get("length_mm")
    if length is not None and not positive(length):
        raise ValueError("패치 길이는 유한한 양수여야 합니다.")
    if (not follow["base_speed"] <= follow["max_cmd"] <= 1
            or not abs(rob["trim"]) < follow["base_speed"]
            or any(type(rob[k]) is not bool for k in ("invert_left", "invert_right"))):
        raise ValueError("모터 출력·방향·직진 보정 설정을 확인하세요.")

    nav = NavMap.load(MAP)
    if map_ref_of(nav) != "mat_ssafy_v3@v0" or type(nav.version) is not int or start not in STARTS:
        raise ValueError("mat_ssafy_v3@v0의 가지 끝 D01~D08에서 시작하세요.")
    nav.entry_at(start)
    departure = Inward(nav, start)
    if not all(cfg["patch"]["colors"].get(color) for color in nav.by_color):
        raise ValueError("매트의 패치 색 설정이 누락됐습니다.")
    link = cfg.get("link", {})
    mqtt = settings_from(link)
    if (any(mqtt[k] for k in ("username", "password", "tls_ca"))
            or os.environ.get("AGV_RECONCILE_ISOLATED") == "1"):
        raise ValueError("별도 MQTT 인증·격리 복구 설정이 없는 2호기 전용 중계 환경을 사용하세요.")
    if (link.get("resume_after_reconnect", False) is not False or link.get("waiting", "zones") != "zones"
            or not 0 < link.get("link_loss_s", 1.0) <= 1.0):
        raise ValueError("연결 복구 자동 출발을 끄고 관제 구역 대기를 사용하세요.")

    print(settings.describe())
    print("%s  %s → %s (%s)  %s:%d" % (
        map_ref_of(nav), start, departure.parent, departure.color, HOST, PORT))
    pose, missing = measurements(profile)
    print("주행 자세 대조용 (자동 조작 없음)  %s" %
          arm.fmt(pose or profile.get("arm", {}).get("_reference_deg")))
    print("렌즈 보정 당시 자세  %s" % arm.fmt(lens.get("arm")))
    print("속도 %g mm/s, 판정 거리 선 %g mm · 패치 %g mm, 색 보정 %s" % (
        rob["speed_mm_s"], geom["ctrl_ahead_mm"], geom["patch_ahead_mm"],
        profile.get("patch", {}).get("autocolor_at", "기록 없음")))
    print("기본 출력 %g, 직진 보정 %g, 좌·우 반전 %s / %s" % (
        follow["base_speed"], rob["trim"], rob["invert_left"], rob["invert_right"]))
    print("진행 방향 패치 길이(mm)  %s, 출발 패치 %s의 H 구간  %s" % (
        length, departure.color, cfg["patch"]["colors"][departure.color]))
    print("공통 초기값이 포함될 수 있습니다. 2호기 실측과 패치 색을 대조하세요.")
    if missing:
        message = "2호기 실측 누락으로 serve 차단  " + ", ".join(missing)
        if live:
            raise ValueError(message)
        print(message)
    return pose, cfg


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode")
    for mode in ("check", "serve"):
        sub = modes.add_parser(mode, allow_abbrev=False)
        sub.add_argument("--start", required=True, choices=STARTS)
        if mode == "serve":
            sub.add_argument("--max-time", required=True, type=float, help="수신기 제한 시간(초)")
            sub.add_argument("--enable-motors", required=True, action="store_true")
    cal = modes.add_parser("calibrate", allow_abbrev=False)
    cal.add_argument("--ctrl-mm", type=float, required=True)
    cal.add_argument("--patch-mm", type=float, required=True)
    cal.add_argument("--speed-mm-s", type=float)
    cal.add_argument("--patch-length-mm", type=float)
    cal.add_argument("--write", action="store_true", required=True)
    a = parser.parse_args(argv)
    if not a.mode:
        parser.error("check, calibrate, serve 중 하나를 지정하세요.")
    live = a.mode == "serve"
    if live and not positive(a.max_time):
        parser.error("serve에는 유한한 양수 --max-time이 필요합니다.")
    try:
        if a.mode == "calibrate":
            return calibrate(a)
        local = check_identity(live)
        pose, cfg = check_profile(a.start, live)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        parser.error("주행 준비 오류  %s" % exc)
    if not live:
        print("파일 점검 완료. 로컬 기체 ID %s. 장비·통신·실측은 확인하지 않았습니다." %
              (local or "미등록"))
        return 0

    confirmation = ROBOT + " " + a.start
    print("빈 차·본선 방향·정지 영상·실측·전용 중계·회전 공간·전원 차단 수단을 확인하세요.")
    try:
        if not sys.stdin.isatty() or input("관제 주문으로 움직입니다. 확인 입력 [%s] " %
                                          confirmation).strip() != confirmation:
            parser.error("현장 확인이 없어 시작하지 않습니다.")
        check_identity(True)
        if robotcfg.resolve(robot=ROBOT).cfg != cfg:
            raise ValueError("확인 대기 중 주행 설정이 바뀌었습니다.")
        current = camera_pose()
        if arm.pose_diff(current, pose) > arm.POSE_TOL_DEG:
            raise ValueError("측정 자세와 현재 자세가 다릅니다. 현재 %s" % arm.fmt(current))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.error(str(exc))
    except (EOFError, KeyboardInterrupt):
        return 2
    from .. import explore
    return explore.main(["--mode", "serve", "--robot", ROBOT, "--map", MAP,
                         "--start", a.start, "--mqtt-host", HOST, "--mqtt-port", str(PORT),
                         "--no-arm", "--max-time", str(a.max_time), "--enable-motors"])


if __name__ == "__main__":
    sys.exit(main())
