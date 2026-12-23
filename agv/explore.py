# -*- coding: utf-8 -*-
"""JETANK 탐색 주행: 라인을 따라 돌며 색 패치·갈림길을 기록하고, 안 가 본 가지를 골라 맵을 완성한다.

저장소 루트에서 실행:
    # 1) 모터 없이 검출만 (손으로 밀거나 다른 프로그램으로 조종). 처음엔 꼭 이걸로 확인
    python3 -m agv.explore --mode passive --record

    # 2) 자율 주행 + 갈림길에서 사람에게 묻기
    python3 -m agv.explore --mode ask --enable-motors

    # 3) 완전 자율 탐색(다 돌면 출발 패치에서 멈춤)
    python3 -m agv.explore --mode drive --enable-motors --record

    # 색 보정 전 첫 바퀴: 갈림길은 늘 왼쪽(시계 방향이면 바깥 큰 고리), V자는 안 들어감,
    # 한 바퀴 돌아온 것을 알아보면 스스로 멈춤. 녹화본으로 autocolor
    python3 -m agv.explore --mode lap --enable-motors --record --view

    # 녹화 영상으로 검출만 다시 돌리기(노트북에서도 됨)
    python3 -m agv.explore --camera video:data/runs/<run>/camera.mp4

    # 실시간 화면: 어느 모드든 --view를 붙이고 노트북·폰 브라우저에서 http://<젯슨 IP>:8080
    python3 -m agv.explore --mode drive --enable-motors --view

    # 4) 완성된 맵에서 목표 패치로 가기(주황 패치 조금 앞에 놓고 출발, 목표 패치 가운데에서 멈춤)
    python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to N05 --enable-motors
    #    스퍼 끝에 주차했다가 3초 뒤 후진해 나와 파랑으로(--then은 쉼표로 여러 개)
    python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to D03 --then N02 --enable-motors
    #    반대 방향(탐색과 반대로 놓음)으로 출발. 목표가 뒤쪽이면 패치 가운데·스퍼 끝에서 유턴
    python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --reverse --to N07 --enable-motors
    #    정해진 경로 따라가기(서버 주문의 nodes와 같은 뜻)
    python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --route N01,J02,J07,N03 --enable-motors
    #    모터 없이 위치 추적만 확인(손으로 밀기·녹화 영상): passive에 --map
    python3 -m agv.explore --camera video:data/runs/<run>/camera.mp4 --map maps/field_v2.json

    # 5) 서버 주문으로 움직이기(MQTT): 시작 노드 조금 앞에 놓고 첫 주문을 기다림. agv/link/
    MQTT_HOST=192.168.0.10 python3 -m agv.explore --mode serve --map maps/mat_ssafy_v3.json --start N01 --enable-motors
    python3 -m agv.explore --camera video:data/runs/<run>/camera.mp4 --map maps/field_v2.json

카메라로 찍을 때는 시작하면서 저장해 둔 카메라 자세(arm.servo_angles, camtool arm으로 정함)로 팔을 맞춘다.
--no-arm이면 팔을 건드리지 않는다. 녹화 영상 재생은 팔을 건드리지 않는다.

결과: data/runs/<시각>/events.jsonl, trace.jsonl(회전 기록, 맵 모양 계산용) (+ camera.mp4, debug/*.jpg)
맵 만들기: python3 mapping/build_map.py data/runs/<시각>/events.jsonl -o maps/<이름>.json
Ctrl+C로 언제든 멈춘다(모터 정지 후 end 이벤트 기록).
"""
import argparse
from contextlib import ExitStack
import io
import json
import os
import sys
import time

import cv2

from .hw import NullMotors, make_motors, open_camera
from .linecam import DEFAULT_CONFIG, draw_debug
from .runner import ExploreRunner
from .nav import NavMap, Navigator
from .topo import EventLogger, Explorer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load_settings(config=None, robot=None):
    """설정 읽기(robotcfg.Resolved). config를 주면 그 파일 하나만, 아니면 공통 + 로봇 파일."""
    from .robotcfg import resolve
    return resolve(config, robot, DEFAULT_CONFIG)


def load_config(path=None, robot=None):
    return load_settings(path, robot).cfg


def add_config_args(ap):
    """--config / --robot (모든 도구 공통)."""
    ap.add_argument("--robot", "--robot-id", dest="robot", default=None,
                    help="로봇 ID(예: physical-1). 기본은 환경 변수 AGV_ROBOT_ID, 그다음 agv/config/robot_id 파일. "
                         "정하면 agv/config/robots/<ID>/explore.json을 공통 설정 위에 덮어 읽고, 현장 도구는 거기에 씀. "
                         "serve의 MQTT 토픽 ID도 이것")
    ap.add_argument("--config", default=None,
                    help="설정 파일 하나만 쓰기(영상 재생 실험 등). 기본은 agv/config/explore.json + 로봇 파일")


def settings_from_args(ap, a):
    """add_config_args로 받은 값으로 설정을 읽는다. a.settings, a.config(현장 도구가 쓸 파일)를 채움."""
    try:
        res = load_settings(a.config, a.robot)
    except ValueError as e:
        ap.error(str(e))
    a.settings = res
    a.config = res.write_path
    return res


def make_ask_fn(motors, view=None):
    def ask(suggestion, hint=None):
        motors.stop()
        if view is not None:
            view.add_event({"type": "note", "msg": u"갈림길 질문 대기 - SSH 터미널에서 l/r 입력%s" % (
                u" (%s)" % hint if hint else u"")})
        try:
            ans = input(u"\n갈림길이에요%s. [l]왼쪽 / [r]오른쪽 (Enter = 추천 %s): " % (
                u"(%s)" % hint if hint else u"", suggestion)).strip().lower()
        except EOFError:
            ans = ""
        if ans.startswith("l"):
            return "left"
        if ans.startswith("r"):
            return "right"
        return suggestion
    return ask


def _note_camera_calib(cfg, logger, runner, path=None):
    """렌즈 보정값(로봇 폴더의 camera_calib.json)이 있으면 기록하고, 지금 카메라 설정과 맞는지 본다.
    지금은 주행에 쓰지 않는다(바닥 mm 좌표계 단계에서 씀)."""
    path = path or os.path.join(HERE, "config", "camera_calib.json")
    if not os.path.exists(path):
        return
    try:
        with io.open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (IOError, ValueError):
        print(u"camera_calib.json을 못 읽었어요.")
        return
    c = cfg["camera"]
    now = [c.get("capture_width"), c.get("capture_height"), c.get("flip", 0)]
    was = [d.get("capture_size", [None, None])[0], d.get("capture_size", [None, None])[1],
           d.get("camera", {}).get("flip", 0)]
    ok = now == was
    if not ok:
        print(u"[주의] 렌즈 보정값은 capture %sx%s flip %s에서 찍었는데 지금 설정은 %sx%s flip %s예요. "
              u"다시 찍어야 맞아요." % tuple(was + now))
    from .arm import calib_pose_warning
    w = calib_pose_warning(cfg, d.get("arm"), u"렌즈 보정값")
    if w:
        print(u"[주의] " + w)
    logger.log("note", runner._odo(), msg="camera_calib", model=d.get("model"), rms_px=d.get("rms_px"),
               date=d.get("date"), matches_camera=ok, matches_arm=w is None)


def _nav_rows(nav):
    if nav is None:
        return []
    w = nav.where() or {}
    here = u"모름" if not w.get("known") else u"%s -> %s %s(후보 %d)" % (
        w.get("last_node") or u"?", w.get("next_node"), u"[반대 방향] " if w.get("dir") == "rev" else u"",
        w.get("candidates", 0))
    return [(u"목표", u"%s%s" % (nav.target or u"-", u" / 끝 %s" % nav.final if nav.final != nav.target else u"")),
            (u"위치", here)]


def _speedcal(a, cfg):
    if a.speedcal != "auto":
        return a.speedcal == "on"
    if a.mode == "lap":
        on = bool(cfg["patch"].get("autocolor_at"))
        msg = (u"켬(색 보정 %s)" % cfg["patch"]["autocolor_at"]) if on else \
            u"끔(아직 색을 안 잡아서. 색 보정 뒤 확인 바퀴에서 켜짐)"
        print(u"속도 보정: " + msg)
        return on
    return None


def _offmat_text(an):
    sides = sorted(getattr(an, "dropped_sides", None) or [])
    if not sides:
        return u"-"
    return u"화면 %s 끝의 어두운 바닥을 라인에서 뺌" % u"·".join({"left": u"왼쪽", "right": u"오른쪽"}[x] for x in sides)


def _lost_text(runner):
    if runner.lost_s <= 0:
        return u"-"
    side = getattr(runner, "search_side", None)
    if side:
        return u"%.1f초째, 라인이 나간 %s으로 돌며 찾는 중" % (runner.lost_s, {"left": u"왼쪽", "right": u"오른쪽"}[side])
    return u"%.1f초째" % runner.lost_s


def _thr_text(an):
    if an is None or getattr(an, "v_max", None) is None:
        return u"-"
    if an.mat_v is None:
        return u"%.0f보다 어두우면 (고정값)" % an.v_max
    if an.line_v is None:
        return u"%.0f (테이프가 안 보임, 매트 %.0f)" % (an.v_max, an.mat_v)
    return u"%.0f보다 어두우면 (테이프 %.0f, 매트 %.0f)" % (an.v_max, an.line_v, an.mat_v)


def _status_rows(a, runner, elapsed, left, right, fps, nav=None):
    choice = runner.choice or u"-"
    return _nav_rows(nav) + [
        (u"모드", a.mode + (u"" if a.enable_motors or a.mode == "passive" else u" (모터 꺼짐)")),
        (u"경과", u"%.1f초" % elapsed),
        (u"이동거리", u"%.0f mm" % runner.odo),
        (u"주행 상태", {"follow": u"라인 추종", "reverse": u"후진(막다른 길)",
                     "pivot": u"제자리 회전", "hold": u"대기",
                     "park": u"스퍼 끝 주차"}.get(runner.state, runner.state)),
        (u"갈림길 판정", u"%s / 고른 쪽 %s" % (runner.junc.state, choice)
         + (u" (늘 %s)" % {"left": u"왼쪽", "right": u"오른쪽"}[runner.lap_side] if a.mode == "lap" else u"")),
        (u"패치", runner.patch.active or u"-"),
        (u"라인 문턱", _thr_text(runner.last_an)),
        (u"매트 밖 바닥", _offmat_text(runner.last_an)),
        (u"라인 놓침", _lost_text(runner)),
        (u"모터 L / R", u"%.2f / %.2f" % (left, right)
         + (u" (회전 중 멈춤 -> 출력 x%.2f)" % runner.stall.boost if runner.stall.boost > 1.01 else u"")),
        (u"속도 보정", (u"%.0f mm/s (패치 %d번 보정)" % (runner.speed_mm_s, runner.cal.n)) if runner.cal.enabled
         else u"꺼짐 (%.0f mm/s 고정)" % runner.speed_mm_s),
        (u"처리 속도", u"%.1f fps" % fps if fps else u"-"),
    ]


def _make_tasks(a, cfg, rid, note, controller=None, navmap=None):
    """주행 영상을 공유한다. 명시적으로 주입된 제어기가 없으면 관측만 가능하다."""
    from . import arm as arm_mod
    from .perception.shelf import ShelfLayout, camera_from_config, load_config
    from .task import TaskExecutor, ThreadedArm
    pcfg = load_config(robot=rid)
    if controller is not None and getattr(controller, 'direct_taught_tasks', False) is True:
        from .task.carry_executor import CarryTaskExecutor
        from .task.onboard_arm_factory import make_onboard_arm
        arm = make_onboard_arm(controller, controller.read_pose())
        layout = ShelfLayout.from_map(pcfg, navmap)
        print(u'선반 인식 없이 교시 자세와 현장 확인으로 집기·놓기')
        return CarryTaskExecutor(arm, layout.shelves, verification=controller.task_verification,
                                 use_frames=controller.needs_task_frame)
    drive = arm_mod.saved_pose(cfg)
    observe = dict(drive or {})
    observe.update(dict((str(k), float(v)) for k, v in pcfg["observe_pose"]["servo_angles"].items()))
    if controller is None:
        arm = ThreadedArm(lambda ang: arm_mod.move(ang, settle_s=1.0), grip_fn=None,
                          read_fn=lambda: arm_mod.read_pose(("1", "5")), servo_angles=drive)
    else:
        from .task.onboard_arm_factory import make_onboard_arm
        arm = make_onboard_arm(controller, controller.read_pose())
    print(u"선반 작업 켬: 관측 자세 %s, 주행 자세 %s, 집기·놓기 %s" % (
        arm_mod.fmt(observe), arm_mod.fmt(drive), u"주입된 제어기" if controller is not None else u"팔 동작 없음(보기만 됨)"))
    return TaskExecutor(pcfg, camera_from_config(pcfg, rid), ShelfLayout.from_map(pcfg, navmap), arm, observe, drive,
                        log=note, arm_timeout_s=240.0 if controller is not None else 30.0)


def _start_link(a, cfg, nav, nmap, runner, logger, controller=None):
    """serve: MQTT 연결과 주문 처리기. 실패하면 (None, None)."""
    from .link import LinkController, MqttLink, settings_from
    from .link.battery import make_battery
    lc = cfg.get("link") or {}
    res = getattr(a, "settings", None)
    rid = (res.robot if res is not None else None) or lc.get("robot_id") or cfg["robot"].get("id", "agv1")

    def note(msg, **kw):
        logger.log("note", runner._odo(), msg=msg, **kw)
    link, complete = None, False
    try:
        st = settings_from(lc)
        if a.mqtt_host:
            st["host"] = a.mqtt_host
        if a.mqtt_port:
            st["port"] = a.mqtt_port
        link = MqttLink(rid, st["host"], st["port"], st["username"], st["password"], st["tls_ca"],
                        st["keepalive"])
        link.start()
        tasks = (_make_tasks(a, cfg, rid, note, controller=controller, navmap=nmap)
                 if getattr(a, "tasks", False) else None)
        ctl = LinkController(link, nav, nmap.raw, start_node=a.start, waiting=lc.get("waiting", "zones"),
                             state_hz=lc.get("state_hz", 5.0), link_loss_s=lc.get("link_loss_s", 1.0),
                             resume_after_reconnect=bool(lc.get("resume_after_reconnect", False)),
                             battery=make_battery(lc), log=note, tasks=tasks,
                             slot_driver=getattr(a, "slot_driver", None))
        ctl.attach(runner)
        if controller is not None and getattr(controller, 'requires_task_permit', False) is True:
            controller.bind_task_permit(ctl.permit_shelf_task)
        ok = link.wait_connected(5.0)
        print(u"MQTT %s:%d %s, 로봇 %s, 맵 %s - 첫 주문을 기다려요(첫 노드 %s)" % (
            st["host"], st["port"], u"연결됨" if ok else u"아직 연결 안 됨(계속 다시 시도)", rid,
            ctl.book.map_ref, a.start))
        complete = True
        return ctl, link
    except (OSError, RuntimeError, ValueError, ImportError) as e:
        print(u"MQTT 연결 또는 작업 준비를 못 했어요: %s" % e)
        return None, None
    finally:
        if link is not None and not complete:
            try:
                link.stop()
            except (OSError, RuntimeError):
                pass


def main(argv=None, task_controller=None):
    with ExitStack() as resources:
        return _run(argv, task_controller, resources)


def _run(argv, task_controller, resources):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["passive", "ask", "drive", "lap", "goto", "serve"], default="passive",
                    help="lap: 색 보정 전 첫 바퀴(갈림길은 늘 --lap-side 쪽, 한 바퀴 돌면 멈춤). serve: 서버 주문(MQTT)대로 이동")
    ap.add_argument("--map", default=None, help="goto: 이동에 쓸 맵 JSON(build_map 결과). passive에 주면 위치 추적만")
    ap.add_argument("--to", default=None,
                    help="goto: 목표 노드. 패치 P_<색>이면 패치 가운데, 스퍼 끝 D_<노드>면 스퍼에 들어가 끝에 주차")
    ap.add_argument("--then", default=None, help="goto: 도착한 뒤 이어서 갈 목표들(쉼표로). 스퍼에서는 후진해 나옴")
    ap.add_argument("--wait", type=float, default=3.0, help="goto: --then 목표로 떠나기 전 서 있는 시간(초)")
    ap.add_argument("--route", default=None, help="goto: 따라갈 노드 목록(쉼표로). 서버 주문의 nodes와 같은 뜻")
    ap.add_argument("--start", default=None,
                    help="goto: 처음 보게 될 노드(그 노드 조금 앞에 놓음). 없으면 처음 보이는 패치에서 위치를 잡음")
    ap.add_argument("--reverse", action="store_true",
                    help="goto: 탐색한 방향과 반대로 놓았음(--start/--route 첫 노드로 반대 방향에서 다가감)")
    ap.add_argument("--stop-offset", type=float, default=None,
                    help="goto: 목표 패치 앞 가장자리를 본 뒤 더 갈 거리(mm). 기본 patch.length_mm/2, 없으면 80")
    ap.add_argument("--speedcal", choices=["auto", "on", "off"], default="auto",
                    help="패치 속도 보정. auto: lap 모드는 색을 잡은 뒤(autocolor --write)에만 켬, 나머지 모드는 켬")
    ap.add_argument("--lap-side", choices=["left", "right"], default="left",
                    help="lap 모드에서 갈림길마다 고를 쪽. 매트를 시계 방향으로 돌면 left가 바깥 고리")
    ap.add_argument("--mqtt-host", default=None, help="serve: 브로커 주소(기본 MQTT_HOST, config link.host)")
    ap.add_argument("--mqtt-port", type=int, default=None, help="serve: 브로커 포트(기본 1883)")
    ap.add_argument("--slot-poses", metavar="FILE",
                    help="serve 전용. 실측한 선반 준비 자세와 주행 자세 복귀를 사용한다")
    ap.add_argument("--tasks", action="store_true",
                    help="serve: 주문 끝 동작(선반 load/unload/observe)을 함. 없으면 끝 동작은 무시")
    ap.add_argument("--enable-motors", action="store_true",
                    help="ask/drive 모드에서 실제로 모터를 돌린다(없으면 거부)")
    ap.add_argument("--camera", default="gst", help="gst | jetbot | video:<경로>")
    add_config_args(ap)
    ap.add_argument("--out", default=None, help="결과 폴더(기본 data/runs/<시각>)")
    ap.add_argument("--record", action="store_true",
                    help="camera.mp4, 프레임별 steering.jsonl과 조향 사건 전후의 무손실 원본을 저장")
    ap.add_argument("--debug-every", type=int, default=20, help="N프레임마다 검출 그림 저장(0이면 끔)")
    ap.add_argument("--max-time", type=float, default=None,
                    help="최대 주행 시간(초). 기본 600, lap 모드는 240(한 바퀴를 못 알아봐도 멈추게), serve는 제한 없음")
    ap.add_argument("--max-laps", type=int, default=6, help="출발 패치를 이만큼 지나면 강제 종료")
    ap.add_argument("--no-arm", action="store_true",
                    help="저장한 카메라 자세(arm.servo_angles)로 팔을 맞추지 않음(기본은 맞춤)")
    ap.add_argument("--set-arm", action="store_true", help=argparse.SUPPRESS)   # 예전 옵션. 이제 기본
    ap.add_argument("--fps", type=float, default=20.0)
    ap.add_argument("--view", type=int, nargs="?", const=8080, default=0, metavar="PORT",
                    help="실시간 화면을 웹으로 띄움(기본 포트 8080). 브라우저에서 http://<젯슨 IP>:PORT")
    ap.add_argument("--view-fps", type=float, default=10.0, help="웹 화면 갱신 빈도")
    ap.add_argument("--show", action="store_true",
                    help="OpenCV 창으로 띄움(모니터 연결 또는 ssh -X). q로 정지. 원격이면 --view가 훨씬 빠름")
    a = ap.parse_args(argv)
    if a.tasks and a.no_arm:
        ap.error("--tasks and --no-arm are incompatible: shelf observation moves the arm")

    res = settings_from_args(ap, a)
    cfg = res.cfg
    print(res.describe())
    if a.max_time is None:
        a.max_time = float("inf") if a.mode == "serve" else (240.0 if a.mode == "lap" else 600.0)
    video_mode = a.camera.startswith("video:")
    if video_mode and a.mode != "passive":
        print(u"영상 재생은 passive 모드로만 돌려요.")
        a.mode = "passive"
    a.slot_driver = None
    if a.slot_poses is not None and (a.mode != "serve" or not res.robot or a.tasks or a.no_arm
                                     or a.set_arm or task_controller is not None):
        print(u"--slot-poses는 차량 ID가 있는 serve에서 단독으로 사용하세요.")
        return 2
    nav = None
    then = []
    if a.mode == "serve" and not (a.map and a.start):
        print(u"serve 모드는 --map(맵 JSON)과 --start(놓은 자리 바로 앞 노드)가 필요해요.")
        return 2
    if a.mode in ("goto", "serve") or (a.mode == "passive" and a.map):
        if not a.map:
            print(u"goto 모드는 --map(맵 JSON)이 필요해요.")
            return 2
        if a.mode == "goto" and not (a.to or a.route):
            print(u"goto 모드는 --to(목표 노드)나 --route(노드 목록)가 필요해요.")
            return 2
        nmap = NavMap.load(a.map)
        off = a.stop_offset
        if off is None:
            plen = cfg.get("patch", {}).get("length_mm")
            off = float(cfg.get("nav", {}).get("stop_offset_mm") or (plen / 2.0 if plen else 80.0))
        route = [n.strip() for n in a.route.split(",") if n.strip()] if a.route else None
        then = [n.strip() for n in a.then.split(",") if n.strip()] if a.then else []
        try:
            # 경로를 주면 그 첫 노드 조금 앞에 놓았다고 본다
            nav_class = Navigator
            if a.mode == "serve" and nmap.spur_parent(a.start):
                if route or then or a.to:
                    raise ValueError("spur start requires a server order")
                from .spur_start import SpurNavigator
                nav_class = SpurNavigator
            nav = nav_class(nmap, start=a.start or (route[0] if route else None), stop_offset_mm=off,
                            hold_at_end=bool(then) or a.mode == "serve", start_dir="r" if a.reverse else "f")
            for n in then:
                nav.check_node(n)
            if route:
                nav.set_route(route)
            elif a.to:
                nav.set_goal(a.to)
        except ValueError as e:
            print(u"맵/목표 오류: %s" % e)
            print(u"맵 노드: " + u", ".join(sorted(nmap.nodes)))
            return 2
        print(u"맵 %s(%s): 노드 %d / 목표 %s" % (
            nmap.map_id, u"양방향, 패치 가운데·스퍼 끝에서 유턴" if nmap.reversible else u"탐색한 방향으로만",
            len(nmap.nodes), nav.final or u"없음(위치 추적만)"))
    if a.mode != "passive" and not a.enable_motors:
        print(u"%s 모드는 로봇이 움직여요. 주변을 확인하고 --enable-motors를 붙여 다시 실행하세요." % a.mode)
        return 2

    if a.slot_poses is not None:
        from .slot_map import SlotMap
        from .task.slot_pose import load_profile
        try:
            profile = load_profile(a.slot_poses, res.robot, SlotMap(nmap))
        except ValueError as exc:
            print(u"준비 자세 설정 오류. %s" % exc)
            return 2
        try:
            a.slot_driver = resources.enter_context(profile.connect())
        except Exception as exc:
            print(u"준비 자세 제어기 점검 실패. 주행을 시작하지 않습니다. %s" % exc)
            return 1
        print(u"준비 자세 제어기 연결됨. 5축 주행 자세를 확인했습니다.")

    out = a.out or os.path.join(ROOT, "data", "runs", time.strftime("%Y%m%d-%H%M%S"))
    dbg_dir = os.path.join(out, "debug")
    if not os.path.isdir(dbg_dir):
        os.makedirs(dbg_dir)
    with io.open(os.path.join(out, "config_used.json"), "w", encoding="utf-8") as f:
        used = dict(cfg)
        used["_settings"] = {"robot": res.robot, "robot_source": res.source,
                             "layers": [os.path.relpath(x, ROOT) if x.startswith(ROOT) else x for x in res.layers]}
        f.write(json.dumps(used, ensure_ascii=False, indent=1))

    steering = None
    if a.record:
        from .steering_log import SteeringLog
        steering = SteeringLog(out)
        resources.callback(steering.close)

    arm_res = None
    if task_controller is None and a.slot_driver is None and not video_mode and not a.no_arm:
        from .arm import apply_saved
        arm_res = apply_saved(cfg)

    cam = open_camera(a.camera, cfg["camera"])
    rob = cfg["robot"]
    motors = NullMotors()
    run_mode = "drive" if a.mode in ("goto", "serve") else a.mode
    if a.mode != "passive":
        try:
            motors = make_motors(cfg)
            motors.stop()
        except (OSError, RuntimeError, ValueError, ImportError) as e:
            cam.close()
            print(u"모터를 못 열었어요: %s" % e)
            return 1
        print(u"모터: %s" % motors.driver)

    # 영상 재생이면 영상 시간으로 기록
    clock = time.time
    vt = [0.0]
    if video_mode:
        t0 = time.time()
        clock = lambda: t0 + vt[0]  # noqa: E731

    logger = EventLogger(os.path.join(out, "events.jsonl"), echo=True, clock=clock)
    view = None
    if a.view:
        from .liveview import LiveView, local_ips
        view = LiveView(port=a.view, fps=a.view_fps)
        t_ev0 = [None]
        log_orig = logger.log

        def log_and_show(*args, **kw):
            ev = log_orig(*args, **kw)
            if t_ev0[0] is None:
                t_ev0[0] = ev.get("ts")
            view.add_event(ev, t_ev0[0])
            return ev
        logger.log = log_and_show
        print(u"실시간 화면: " + u", ".join(u"http://%s:%d" % (ip, view.port) for ip in local_ips()))
    if a.show and not os.environ.get("DISPLAY"):
        print(u"--show: DISPLAY가 없어요(ssh -X로 접속했거나 모니터가 있어야 함). 창 없이 계속합니다.")
        a.show = False
    runner = ExploreRunner(cfg, logger, mode=run_mode, explorer=nav or Explorer(max_laps=a.max_laps),
                           ask_fn=make_ask_fn(motors, view), speed_mm_s=rob["speed_mm_s"],
                           robot_id=rob.get("id", "agv1"),
                           map_hint=(nav.m.map_id if nav is not None else None),
                           trace_path=os.path.join(out, "trace.jsonl"), lap_side=a.lap_side,
                           speedcal=_speedcal(a, cfg))
    _note_camera_calib(cfg, logger, runner, res.calib_path)
    ctl = link = None
    writer = None
    period = 1.0 / a.fps
    t_start = time.time()
    last = time.time()
    last_print = 0.0
    n = 0
    fps_meas = 0.0
    held_since = None
    try:
        if a.mode == "serve":
            ctl, link = _start_link(a, cfg, nav, nmap, runner, logger, controller=task_controller)
            if ctl is None:
                runner.stop("link_unavailable")
        if arm_res is not None:
            logger.log("note", runner._odo(), msg="arm_pose", saved=arm_res["saved"], pose=arm_res["pose"],
                       diff_deg=arm_res["diff"], ok=arm_res["ok"])
        t_start = last = time.time()
        print(u"결과 폴더: " + out)
        while not runner.finished:
            frame = cam.read()
            if frame is None:
                if video_mode:
                    runner.stop("video_end")
                    break
                if a.mode != "passive":
                    motors.stop()
                    runner.stop("camera_unavailable")
                    if ctl is not None:
                        ctl.step()
                    break
                continue
            now = time.time()
            if video_mode:
                dt = 1.0 / cam.fps
                vt[0] += dt
            else:
                dt = min(0.2, now - last)    # 갈림길에서 사람 입력을 기다린 시간은 넣지 않음
            if not video_mode and now > last:
                fps_meas = 0.9 * fps_meas + 0.1 / max(1e-3, now - last)
            last = now
            left, right = runner.step(frame, dt)
            motors.set(left, right)
            if steering is not None:
                steering.capture(n, now, dt, frame, runner, left, right)
            if ctl is not None:
                ctl.step(frame=frame)

            if a.record:
                if writer is None:
                    h, w = frame.shape[:2]
                    writer = cv2.VideoWriter(os.path.join(out, "camera.mp4"),
                                             cv2.VideoWriter_fourcc(*"mp4v"), a.fps, (w, h))
                writer.write(frame)
            save = a.debug_every and n % a.debug_every == 0
            if save or a.show or (view is not None and view.want()):
                dbg = draw_debug(frame, runner.last_an, runner.follow, runner.junc, runner.patch,
                                 "%s odo=%.0f L=%.2f R=%.2f" % (runner.state, runner.odo, left, right),
                                 tee=runner.tee)
                if save:
                    cv2.imwrite(os.path.join(dbg_dir, "%06d.jpg" % n), dbg)
                if view is not None:
                    view.publish(dbg)
                if a.show:
                    cv2.imshow("agv", cv2.resize(dbg, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))
                    if (cv2.waitKey(1) & 0xFF) == ord("q"):
                        runner.stop("user_stop")
            if view is not None:
                if view.stop_requested and not runner.finished:
                    runner.stop("web_stop")
                if n % 5 == 0:
                    view.set_status(_status_rows(a, runner, now - t_start, left, right, fps_meas, nav))
            n += 1
            if runner.state == "hold" and a.mode == "goto":
                if then and runner.hold_reason == "nav_hold":
                    if held_since is None:
                        held_since = now
                    elif now - held_since >= a.wait:
                        held_since = None
                        nxt = then.pop(0)
                        nav.hold_at_end = bool(then)
                        nav.set_goal(nxt)
                        print(u"\n다음 목표: %s" % nxt)
                        runner.resume()
                else:
                    runner.stop(runner.hold_reason or "nav_hold")   # 혼자 도는 goto에서는 대기를 풀어 줄 서버가 없음
            if now - last_print > 1.0:
                last_print = now
                sys.stdout.write(u"\r[%5.1fs] odo %6.0fmm  ctrl:%s  patch:%s  cmd %.2f/%.2f   " % (
                    now - t_start, runner.odo, runner.junc.state, runner.patch.active, left, right))
                sys.stdout.flush()
            if now - t_start > a.max_time:
                runner.stop("max_time")
            if not video_mode or view is not None or a.show:   # 영상 재생도 화면을 볼 땐 실제 속도로
                sl = (1.0 / cam.fps if video_mode else period) - (time.time() - now)
                if sl > 0:
                    time.sleep(sl)
    except KeyboardInterrupt:
        runner.stop("user_stop")
    finally:
        preparation = getattr(ctl, "preparation", None)
        if preparation is not None:
            preparation.cancel()
        try:
            motors.stop()
        finally:
            if preparation is not None:
                preparation.wait()
        cam.close()
        if writer is not None:
            writer.release()
        if not runner.finished:
            runner.stop("error")
        if ctl is not None:
            try:
                ctl.step()      # 마지막 상태(ERROR, 종료 이유)
            finally:
                link.stop()
        logger.close()
        if view is not None:
            view.set_status(_status_rows(a, runner, time.time() - t_start, 0.0, 0.0, fps_meas, nav),
                            finished=runner.finish_reason)
            time.sleep(1.0)      # 브라우저가 마지막 상태를 받아 가도록
            view.close()
        if a.show:
            cv2.destroyAllWindows()
    print(u"\n종료: %s" % runner.finish_reason)
    if a.slot_driver is not None and runner.finish_reason in ("link_unavailable", "camera_unavailable"):
        return 1
    if nav is not None:
        print(u"마지막 위치 추정: %s" % json.dumps(nav.where(), ensure_ascii=False))
        if a.mode == "goto":
            return 0 if runner.finish_reason == "nav_arrived" else 1
    if a.mode == "lap":
        if runner.lap_mm:
            print(u"한 바퀴를 돌아왔어요(한 바퀴 %.1fm)." % (runner.lap_mm / 1000.0))
        print(u"색 보정: python3 -m agv.tools.autocolor %s" % out)
        print(u"이 주행은 색이 안 맞은 상태라 맵을 만들지 않아요.")
    else:
        print(u"맵 만들기: python3 mapping/build_map.py %s -o maps/<이름>.json" % os.path.join(out, "events.jsonl"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
