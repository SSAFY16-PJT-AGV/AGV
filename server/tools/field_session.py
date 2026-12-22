"""One operator console, with independent, observation-only service retries."""
from contextlib import ExitStack
from dataclasses import dataclass
import argparse
import json
import os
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

ROOT = pi_control.ROOT
PROJECT = ROOT / 'AGV-Twin/agvSimulation.uproject'
WEB = 8790
HOME_WEB = 18888
CONFIG = ROOT / 'server/examples/live_two_towers.json'
MODES = {'1': ('live', '실물 관제 + Unreal'), '2': ('web', '실물 관제 웹만'),
         '3': ('sensor', 'Jetson 초음파만 검사 · Pi 불필요'),
         '4': ('check', '집에서 통신 복구 시험 · 장비 불필요'),
         '5': ('demo', '기존 가상 물류 시연 + Unreal · 장비 불필요'),
         '6': ('register', '장비 최초 등록 또는 주소 변경'),
         '7': ('prepare', '촬영 전 준비 · Unreal 빌드 및 가상 브로커 설치'),
         '8': ('risk-demo', 'Unreal 위험도 5단계 반복 · 모의 거리와 위치만 사용')}
PY = getattr(sys, '_base_executable', sys.executable)
HTTP = build_opener(ProxyHandler({}))


def local_env(source):
    env = {k: v for k, v in source.items() if not k.upper().startswith(('AGV_', 'MQTT_'))
           and not k.lower().endswith('_proxy')}
    env.update(PYTHONPATH=os.pathsep.join((str(ROOT), sysconfig.get_paths()['purelib'])),
               PYTHONUTF8='1', PYTHON_DOTENV_DISABLED='1', NO_PROXY='127.0.0.1,localhost')
    if 'AGV_SESSION_SSH' in source:
        env['AGV_SESSION_SSH'] = source['AGV_SESSION_SSH']
    return env


def server_env(source, token, *, config=CONFIG, port=pi_control.TUNNEL, robot='physical-1'):
    spec = json.loads(config.read_text(encoding='utf8'))
    if spec.get('dispatch_enabled') is not False or spec.get('auto_observe') is not False or spec.get('robots') != {}:
        raise ValueError('관측 전용 설정이 필요합니다. 배차, 자동 작업, 등록 로봇을 확인하세요.')
    env = local_env(source)
    env.update(AGV_FIELD_SESSION='1', MQTT_HOST='127.0.0.1', MQTT_PORT=str(port),
               AGV_N02_CAMERA='1', AGV_MAP_TRACKING='1', AGV_PASSIVE_PATCH='1',
               AGV_RISK_PHYSICAL='1', AGV_JETSON_01=robot, AGV_TWIN_UNREAL_TOKEN=token,
               AGV_LIVE_CONFIG=str(config.resolve()))
    return env


def server_cmd(port):
    return [PY, '-B', '-u', '-m', 'uvicorn', 'server.main:app', '--host', '127.0.0.1',
            '--port', str(port), '--no-proxy-headers', '--no-access-log', '--log-level', 'warning']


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

    def retry(self, now, reason):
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

    def pause(self):
        """Stop the client while its SSH transport is unverified."""
        if self.process is not None:
            self.stop()
            self.process = None
        self.due = 0
        self.delay = 1


def services(mode, settings, env, token):
    children = local_env(env)
    sensor = [PY, '-B', '-u', '-m', 'server.tools.jetson_esp32', '--session']
    if mode == 'sensor':
        return [Worker('초음파', sensor + ['--sensor-only'], children)]
    tunnel = session_ssh.batch(pi_control.ssh_args(settings), env)
    api = server_env(env, token, robot=settings.get('AGV_JETSON_01', 'physical-1'))
    camera = [PY, '-B', '-u', '-m', 'server.tools.jetson_patch', '--session', '--slot', '01']
    if settings.get('AGV_LOOP_FORWARD') == '1':
        if session_ssh.range_calibration_matches(settings):
            camera.append('--loop-forward')
        else:
            print('Jetson 보정 장비가 일치하지 않아 패치 중심만 표시합니다.')
    return [Worker('Pi', tunnel, children), Worker('관제', server_cmd(WEB), api),
            Worker('Jetson 위치', camera, children), Worker('초음파', sensor, children)]


def owns_listener(worker, port):
    process = worker.process
    if process is None or process.poll() is not None:
        return False
    try:
        return pi_control.listening(process.pid, port)
    except (OSError, subprocess.SubprocessError):
        return False


def tick_services(workers, now, *, sensor_only=False):
    if sensor_only:
        workers[0].tick(now)
        return False

    tunnel, *clients = workers
    tunnel.tick(now)
    # Do not let MQTT clients connect to a different process using the local port.
    # First verify the listener on initial startup and after every SSH restart.
    if not owns_listener(tunnel, pi_control.TUNNEL):
        for worker in clients:
            worker.pause()
        return False

    for worker in clients:
        worker.tick(now)
    return owns_listener(clients[0], WEB)


def dashboard_ready(port):
    try:
        with HTTP.open(f'http://127.0.0.1:{port}/field/status', timeout=1) as response:
            data = json.load(response)
            return isinstance(data, dict) and 'pi' in data
    except (OSError, ValueError):
        return False


def live(mode):
    sensor_only = mode == 'sensor'
    settings = session_ssh.load_settings(sensor_only)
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
        workers = services(mode, settings, env, token)
        for worker in workers:
            resources.callback(worker.stop)
        print('이 창을 유지하세요. 종료는 Ctrl+C · 주행과 팔 명령은 보내지 않습니다.')
        pending = not sensor_only
        url = f'http://127.0.0.1:{WEB}/control/'
        if pending:
            print('관제', url)
        while agent.poll() is None:
            ready = tick_services(workers, time.monotonic(), sensor_only=sensor_only)
            if pending and ready and dashboard_ready(WEB):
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
    if mode == 'register':
        session_ssh.setup()
    elif mode == 'prepare':
        ensure_demo()
        ensure_unreal(refresh=True)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', choices=[m[0] for m in MODES.values()])
    args = parser.parse_args()
    while True:
        mode = args.mode
        if mode is None:
            print('\nAGV · 촬영 관제   |   처음 연결하는 장비는 6번부터 시작하세요.')
            for number, (_, label) in MODES.items():
                print(f'  {number}   {label}')
            choice = input('실행 번호 (0 종료) > ').strip()
            if choice == '0':
                return 0
            if choice not in MODES:
                continue
            mode = MODES[choice][0]
        try:
            execute(mode)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, TimeoutError) as exc:
            print(f'실행 중단 · {exc}', file=sys.stderr)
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
