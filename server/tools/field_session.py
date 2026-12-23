"""One operator console. Only observation services retry automatically."""
from contextlib import ExitStack
from dataclasses import dataclass
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import sysconfig
import time
from urllib.request import build_opener, ProxyHandler
import webbrowser

from server.tools import pi_control, session_ssh
from server.tools.field_setup import ensure_demo, ensure_unreal
from server.tools.live_unreal import _default_editor, editor_environment, launch
from server.transit_identity import check_acl, check_binding, transit_robot

ROOT = pi_control.ROOT
PROJECT = ROOT / 'AGV-Twin/agvSimulation.uproject'
WEB = 8790
HOME_WEB = 18888
CONFIG = ROOT / 'server/examples/live_two_towers.json'
MODES = {'02': ('transfer02', '통합 관제 + Unreal · 1·2호기 선택 · 이동과 상품 운반'),
         '02K': ('fleetkey', '통합 관제 + Unreal · 등록한 키 사용'),
         '02P': ('proof02', '통합 명령·집기·운반·적재 복원 모의 검사 · 장비 불필요'),
         '02D': ('drive02', '기존 2호기 빈 차 전용 시험 · TeamServe'),
         '02DK': ('drive02key', '기존 2호기 빈 차 전용 시험 · 등록한 키 사용'),
         '02S': ('register02', '2호기와 Pi에 로그인 키 등록 · 선택 사항'),
         '02R': ('renew02', '2호기 주행 인증서 만료 시 갱신'),
         '02T': ('test02', '2호기 오프라인 모의 주행 검사 · 장비 불필요'),
         'I': ('devices', '1·2호기 등록과 보정 상태 보기 · 장비 불필요'),
         '1': ('live', '실물 관제 + Unreal'), '2': ('web', '실물 관제 웹만'),
         '3': ('sensor', 'Jetson 초음파만 검사 · Pi 불필요'),
         '4': ('check', '집에서 통신 복구 시험 · 장비 불필요'),
         '5': ('demo', '기존 가상 물류 시연 + Unreal · 장비 불필요'),
         '6': ('register', '1호기·Pi 최초 등록 또는 주소 변경'),
         '7': ('prepare', '촬영 전 준비 · Unreal 빌드 및 가상 브로커 설치'),
         '8': ('risk-demo', 'Unreal 위험도 5단계 반복 · 모의 거리와 위치만 사용'),
         '9': ('integrated', '관제탑 + AGV 주행 관제 + Unreal · 새 TeamServe 세션 필요')}
PY = getattr(sys, '_base_executable', sys.executable)
HTTP = build_opener(ProxyHandler({}))


def local_env(source):
    # A single process must own the station, including its startup and shutdown.
    env = {k: v for k, v in source.items() if not k.upper().startswith(('AGV_', 'MQTT_', 'UVICORN_'))
           and k.upper() != 'WEB_CONCURRENCY'
           and not k.lower().endswith('_proxy')}
    env.update(PYTHONPATH=os.pathsep.join((str(ROOT), sysconfig.get_paths()['purelib'])),
               PYTHONUTF8='1', PYTHON_DOTENV_DISABLED='1', NO_PROXY='127.0.0.1,localhost')
    if 'AGV_SESSION_SSH' in source:
        env['AGV_SESSION_SSH'] = source['AGV_SESSION_SSH']
    return env


def server_env(source, token, *, config=CONFIG, port=pi_control.TUNNEL, robot='physical-1', slot='01'):
    if slot != '01' and robot != transit_robot(slot):
        raise ValueError('주행 차량 번호와 ID가 다릅니다.')
    spec = json.loads(config.read_text(encoding='utf8'))
    if spec.get('dispatch_enabled') is not False or spec.get('auto_observe') is not False or spec.get('robots') != {}:
        raise ValueError('관측 전용 설정이 필요합니다. 배차, 자동 작업, 등록 로봇을 확인하세요.')
    env = local_env(source)
    env.update(AGV_FIELD_SESSION='1', MQTT_HOST='127.0.0.1', MQTT_PORT=str(port),
               AGV_N02_CAMERA='1', AGV_N02_SHELVES='1', AGV_MAP_TRACKING='1', AGV_PASSIVE_PATCH='1',
               AGV_RISK_PHYSICAL='1', AGV_RISK_SLOT=slot, AGV_TWIN_UNREAL_TOKEN=token,
               AGV_LIVE_CONFIG=str(config.resolve()))
    env['AGV_JETSON_' + slot] = robot
    return env


def server_cmd(port):
    return [PY, '-B', '-u', '-m', 'uvicorn', 'server.main:app', '--host', '127.0.0.1',
            '--port', str(port), '--workers', '1', '--no-proxy-headers', '--no-access-log', '--log-level', 'warning']


def transit_environment(folder, *, slot='01'):
    """Reject the wrong or a reused session before opening SSH. The API owns the session lock."""
    path = Path(folder).resolve(strict=True)
    config = json.loads((path / 'session.json').read_bytes())
    check_binding(config, slot)
    if slot == '02' or 'slot' in config:
        check_acl(path, slot)
    if not isinstance(config, dict) or config.get('editor_port') != WEB:
        raise ValueError(f'통합 관제에는 -TeamServe -EditorPort {WEB} 세션이 필요합니다.')
    if any((path / name).exists() for name in ('STOP', 'local.key', 'submitted.json', 'arrivals.jsonl', 'broker.log')):
        raise ValueError('이미 사용한 주행 세션입니다. 새 세션 폴더를 지정하세요.')
    broker = Path(os.environ.get('AGV_TRANSIT_MOSQUITTO') or ROOT / '.venv/mqtt-tools/mosquitto.exe')
    if not broker.is_file():
        raise ValueError('AGV_TRANSIT_MOSQUITTO에 설치된 mosquitto.exe의 경로를 지정하세요.')
    return {'AGV_TRANSIT_FOLDER': str(path), 'AGV_TRANSIT_MOSQUITTO': str(broker.resolve()),
            'AGV_TRANSIT_SLOT': slot}


def viewer(port, token, live):
    env = editor_environment(os.environ, {'AGV_TWIN_UNREAL_TOKEN': token}, port)
    env.pop('AGV_OBSERVATION_API_TOKEN', None)
    if live:
        env['AGV_TWIN_SHOW_OBSERVATIONS'] = '1'
    return launch(_default_editor(), PROJECT, env, play=True)


@dataclass
class Worker:
    name: str
    cmd: list
    env: dict
    process: object = None
    due: float = 0
    started: float = 0
    delay: int = 1
    restart: bool = True

    def retry(self, now, reason):
        if not self.restart:
            raise RuntimeError(f'[{self.name}] {reason} · 주행 서버는 자동 재시작하지 않습니다. 차량 상태를 확인하세요.')
        print(f'[{self.name}] {reason} · {self.delay}초 후 다시 연결합니다.', flush=True)
        self.due = now + self.delay
        self.delay = min(15, self.delay * 2)

    def tick(self, now):
        if self.process is not None:
            if self.process.poll() is None:
                return
            self.process = None
            if now - self.started > 30:
                self.delay = 1
            self.retry(now, '연결 종료')
        if now >= self.due:
            try:
                self.process = subprocess.Popen(self.cmd, env=self.env, cwd=ROOT, stdin=subprocess.DEVNULL)
            except OSError as exc:
                self.retry(now, f'실행 오류 {exc.errno}')
                return
            self.started = now

    def stop(self):
        pi_control.stop(self.process)


def services(mode, settings, env, token, *, transit=None):
    children = local_env(env)
    sensor = [PY, '-B', '-u', '-m', 'server.tools.jetson_esp32', '--session']
    slot = transit['AGV_TRANSIT_SLOT'] if transit is not None else '01'
    robot = settings.get('AGV_JETSON_' + slot, 'physical-1')
    if transit is not None and (mode not in ('live', 'web') or robot != transit_robot(slot)):
        raise ValueError(f'통합 주행 세션에는 {transit_robot(slot)}을 등록하세요.')
    if mode == 'sensor':
        return [Worker('초음파', sensor + ['--sensor-only'], children)]
    tunnel = session_ssh.batch(pi_control.ssh_args(settings), env)
    api = server_env(env, token, robot=robot, slot=slot)
    if transit is not None:
        sensor_env = children.copy()
        if slot == '02':
            target = session_ssh.check_vehicle(settings, slot)
            sensor_env.update(AGV_SENSOR_SLOT=slot, AGV_SENSOR_TARGET=target)
            sensor.extend(['--slot', slot])
        api.update(transit)
        # The AGV receiver already owns the Jetson camera. Start only the USB range reader.
        return [Worker('Pi', tunnel, children), Worker('통합 관제', server_cmd(WEB), api, restart=False),
                Worker('초음파', sensor, sensor_env)]
    camera = [PY, '-B', '-u', '-m', 'server.tools.jetson_patch', '--session', '--slot', '01']
    if settings.get('AGV_LOOP_FORWARD') == '1':
        camera.append('--loop-forward')
    return [Worker('Pi', tunnel, children), Worker('관제', server_cmd(WEB), api),
            Worker('Jetson 위치', camera, children), Worker('초음파', sensor, children)]


def dashboard_ready(port):
    try:
        with HTTP.open(f'http://127.0.0.1:{port}/field/status', timeout=1) as response:
            data = json.load(response)
            return isinstance(data, dict) and 'pi' in data
    except (OSError, ValueError):
        return False


def live(mode, *, transit=None):
    sensor_only = mode == 'sensor'
    slot = transit['AGV_TRANSIT_SLOT'] if transit is not None else '01'
    settings = session_ssh.load_settings(sensor_only, slot=slot)
    if transit is not None:
        session_ssh.check_vehicle(settings, slot)
    if not sensor_only:
        pi_control.WEB = WEB
        pi_control.check_ports()
    if mode == 'live':
        try:
            ensure_unreal()
        except (RuntimeError, OSError, ValueError) as error:
            print(f'Unreal 준비 실패 · {error}\n관제 웹은 계속 실행합니다.')
            mode = 'web'
    token = secrets.token_urlsafe(32)
    with ExitStack() as resources:
        env, agent = resources.enter_context(session_ssh.unlocked())
        workers = services(mode, settings, env, token, transit=transit)
        for worker in workers:
            resources.callback(worker.stop)
        if transit is not None:
            print(f'통합 관제 · {transit_robot(slot)} 전용 · 별도 주행 명령을 기다립니다. 차량 정지 후 Ctrl+C로 종료하세요.')
        else:
            print('이 창을 유지하세요. 종료는 Ctrl+C · 주행과 팔 명령은 보내지 않습니다.')
        pending = not sensor_only
        url = f'http://127.0.0.1:{WEB}/control/'
        if pending:
            print('관제', url)
        while agent.poll() is None:
            for worker in workers:
                worker.tick(time.monotonic())
            if pending and dashboard_ready(WEB):
                pending = False
                webbrowser.open(url)
                if mode == 'live':
                    try:
                        resources.callback(pi_control.stop, viewer(WEB, token, True))
                    except OSError as exc:
                        print('Unreal 시작 실패 · 관제 웹은 유지됩니다.', exc)
            time.sleep(.7)
        raise RuntimeError('인증 세션이 종료됐습니다. AGV.cmd를 다시 실행하세요.')


def execute(mode):
    if mode in ('transfer02','fleetkey'):
        from field02.transfer_session import start
        start(use_key=mode=='fleetkey')
    elif mode == 'proof02':
        import unittest
        suite = unittest.defaultTestLoader.loadTestsFromNames([
            'server.tests.test_transfer_pipeline', 'server.tests.test_manual_transfer',
            'server.tests.test_live_twin_restore', 'server.tests.test_live_patch_move',
            'server.tests.test_unified_console', 'server.tests.test_attended_hold', 'server.tests.test_fleet_startup'])
        if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
            raise RuntimeError('운반 모의 검사 실패')
        print('통합 관제 모의 검사 통과 · 실제 모터, 팔, MQTT, Unreal 미사용')
    elif mode == 'devices':
        from field02.readiness import display
        display()
    elif mode in ('drive02', 'drive02key'):
        from field02.drive_session import start
        start(use_key=mode == 'drive02key')
    elif mode == 'register02':
        session_ssh.setup(slot='02')
    elif mode == 'renew02':
        from field02.renew_pair import renew
        renew()
    elif mode == 'test02':
        from field02.offline_report import main as verify
        verify()
    elif mode == 'register':
        session_ssh.setup()
    elif mode == 'prepare':
        ensure_demo()
        ensure_unreal()
        print('UE 5.7 프로젝트와 격리 브로커 준비 완료')
    elif mode in ('check', 'risk-demo'):
        ensure_demo()
        from server.tools.field_rehearsal import run
        if mode == 'risk-demo':
            ensure_unreal()
            run(show_twin=True)
        else:
            run()
    elif mode == 'demo':
        ensure_demo()
        ensure_unreal()
        from server.tools import live_continuous_demo
        token = secrets.token_urlsafe(32)
        os.environ['AGV_TWIN_UNREAL_TOKEN'] = token

        def start():
            webbrowser.open(f'http://127.0.0.1:{HOME_WEB}/control/')
            return viewer(HOME_WEB, token, False)

        out = ROOT / 'data' / ('rehearsal-' + time.strftime('%Y%m%d-%H%M%S'))
        live_continuous_demo.run(out, web_port=HOME_WEB, unreal_auth=True, timeout=480, launch_twin=start)
    else:
        live(mode)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('mode', nargs='?', choices=[m[0] for m in MODES.values()])
    parser.add_argument('--transit-folder', type=Path, help='새 TeamServe 세션 폴더 (integrated 전용)')
    parser.add_argument('--slot', choices=('01', '02'), help='integrated 또는 register 전용, 기본 01')
    args = parser.parse_args()
    if args.slot is not None and args.mode not in ('integrated', 'register'):
        parser.error('--slot은 integrated 또는 register와 함께 사용하세요.')
    if (args.mode == 'integrated') != (args.transit_folder is not None):
        parser.error('통합 모드는 integrated --transit-folder 폴더 형식으로 실행하세요.')
    while True:
        mode = args.mode
        if mode is None:
            print('\nAGV · 통합 관제   |   이동·운반은 02, 장비 없이 검사는 02P')
            for number, (_, label) in MODES.items():
                print(f'  {number}   {label}')
            choice = input('실행 번호 (0 종료) > ').strip().upper()
            if choice in ('01','02L'):
                choice = '02'
            if choice == '0':
                return 0
            if choice not in MODES:
                continue
            mode = MODES[choice][0]
        try:
            if mode == 'integrated':
                folder = args.transit_folder
                if folder is None:
                    text = input('새 TeamServe 세션 폴더 경로 (Enter 취소) > ').strip().strip('"')
                    if not text:
                        continue
                    folder = Path(text)
                live('live', transit=transit_environment(folder, slot=args.slot or '01'))
            elif mode == 'register' and args.slot:
                session_ssh.setup(slot=args.slot)
            else:
                execute(mode)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
            detail = str(exc)
            if mode in ('drive02','drive02key','register02','renew02','transfer02','fleetkey') and (
                    isinstance(exc, (OSError,subprocess.SubprocessError,KeyError))
                    or 'field-session=' in detail or len(detail)>220):
                detail = f'{type(exc).__name__} · 장비 등록, 통신과 세션 상태를 확인하세요.'
            print(f'실행 중단 · {detail}', file=sys.stderr)
            if args.mode:
                return 1
            continue
        if args.mode:
            return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print('\n관제 세션을 종료합니다.')
