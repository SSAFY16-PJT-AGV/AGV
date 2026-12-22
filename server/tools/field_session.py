"""One operator console, with independent, observation-only service retries."""
from contextlib import ExitStack
from dataclasses import dataclass
import argparse
import json
import os
import secrets
import signal
import subprocess
import sys
import sysconfig
import time
from urllib.request import build_opener, ProxyHandler
import webbrowser

from server.tools import pi_control, session_ssh
from server.tools.field_setup import ensure_unreal
from server.tools.live_unreal import _default_editor, editor_environment, launch

ROOT = pi_control.ROOT
PROJECT = ROOT / 'AGV-Twin/agvSimulation.uproject'
WEB = 8790
CONFIG = ROOT / 'server/examples/live_two_towers.json'
MODES = {'1': ('live', '실물 관제 + Unreal'), '2': ('web', '실물 관제 웹만'),
         '3': ('sensor', 'Jetson 초음파만 검사 · Pi 불필요'),
         '6': ('register', '장비 최초 등록 또는 주소 변경'),
         '7': ('prepare', '실물 관제용 Unreal 빌드'),
         '9': ('doctor', 'PC 준비 상태 확인 · 접속 및 장비 변경 없음')}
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


def viewer(port, token):
    env = editor_environment(os.environ, {'AGV_TWIN_UNREAL_TOKEN': token}, port)
    env.pop('AGV_OBSERVATION_API_TOKEN', None)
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

    @property
    def console_child(self):
        return os.name == 'nt' and '--session' in self.cmd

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
                options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if self.console_child else {}
                self.process = subprocess.Popen(self.cmd, env=self.env, cwd=ROOT, stdin=subprocess.DEVNULL, **options)
            except OSError as exc:
                self.retry(now, f'실행 오류 {exc.errno}')
                return
            self.started = now

    def stop(self):
        if self.console_child and self.process is not None and self.process.poll() is None:
            try:
                # Allow the camera/serial reader to close its SSH pipe before changing modes.
                self.process.send_signal(signal.CTRL_BREAK_EVENT)
                self.process.wait(timeout=5)
                return
            except (OSError, subprocess.TimeoutExpired):
                pass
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


class OperatorSession:
    """Keep the private agent for exactly one console, including mode changes."""
    def __init__(self):
        self.stack = ExitStack()
        self.login = None

    def close(self):
        self.login = None
        self.stack.close()

    def authenticate(self, settings, sensor_only):
        session_ssh.validate_targets(settings, sensor_only=sensor_only)
        if self.login is not None and self.login[1].poll() is not None:
            self.close()
        if self.login is None:
            self.login = self.stack.enter_context(session_ssh.unlocked())
        env, agent = self.login
        session_ssh.verify_registered_access(settings, env, sensor_only=sensor_only)
        return env, agent


def console_key():
    if os.name == 'nt' and sys.stdin.isatty():
        import msvcrt
        if msvcrt.kbhit():
            return msvcrt.getwch().lower()
    return ''


def doctor():
    """Read local readiness only. Never unlock the key or query any device."""
    pi_control.WEB = WEB
    def keys():
        if not (session_ssh.KEY.is_file() and session_ssh.KEY.with_suffix('.pub').is_file()):
            raise RuntimeError('6번에서 이 PC를 등록하세요.')

    for name, check in [('Git SSH', session_ssh.git_bin), ('장비 주소 형식', session_ssh.load_settings),
                        ('전용 키 파일', keys), ('로컬 포트 11883 / 8790', pi_control.check_ports),
                        ('관측 전용 설정', lambda: server_env({}, ''))]:
        try:
            check()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f'[확인 필요] {name} · {exc}')
        else:
            print(f'[정상] {name}')
    print('실물 연결과 센서 수신은 현장 장비를 켠 뒤 1~3번에서 확인하세요.')


def live(mode, session):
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
        env, agent = session.authenticate(settings, sensor_only)
        workers = services(mode, settings, env, token)
        for worker in workers:
            resources.callback(worker.stop)
        print('Q 메뉴 복귀 · Ctrl+C 전체 종료 · 주행과 팔 명령은 보내지 않습니다.')
        pending = not sensor_only
        url = f'http://127.0.0.1:{WEB}/control/'
        if pending:
            print('관제', url, '· W 웹 다시 열기 · U Unreal 열기')
        game = None
        last_status = None
        next_status = time.monotonic() + 3
        while agent.poll() is None:
            key = console_key()
            if key == 'q':
                return
            now = time.monotonic()
            ready = tick_services(workers, now, sensor_only=sensor_only)
            if not sensor_only and now >= next_status:
                next_status = now + 5
                status = connection_status(ready)
                if status != last_status:
                    print(status, flush=True)
                    last_status = status
            if not ready or sensor_only:
                time.sleep(.4)
                continue
            starting = pending and dashboard_ready(WEB)
            if starting or key == 'w':
                pending = False
                webbrowser.open(url)
            if (starting and mode == 'live') or key == 'u':
                if game is None or game.poll() is not None:
                    try:
                        if mode != 'live':
                            ensure_unreal()
                        game = viewer(WEB, token)
                        resources.callback(pi_control.stop, game)
                    except (RuntimeError, OSError, ValueError) as exc:
                        print('Unreal 시작 실패 · 관제 웹은 유지됩니다.', exc)
            time.sleep(.5)
        raise RuntimeError('인증 세션이 종료됐습니다. 메뉴에서 다시 선택하세요.')


def connection_status(ready):
    if not ready:
        return 'Pi 터널 또는 관제 시작 대기 · 계정, 장비 IP, SSH 22번 포트를 확인하세요.'
    try:
        with HTTP.open(f'http://127.0.0.1:{WEB}/field/status', timeout=1) as response:
            data = json.load(response)
        if data.get('pi') != 'MQTT 연결됨':
            return 'Pi 터널은 연결됨 · MQTT 대기 중 · Pi의 Mosquitto 실행 상태와 MQTT 포트를 확인하세요.'
        sensor = str(data.get('sensor', ''))
        if sensor.endswith(' cm'):
            sensor = '거리 수신'
        camera = str(data.get('camera', '')).split(' · ')[0]
        return ' | '.join(('MQTT 연결됨', camera, sensor, str(data.get('unreal', ''))))
    except (OSError, ValueError, AttributeError):
        return 'Pi 터널은 연결됨 · 관제 웹 응답 대기 중'


def execute(mode, session):
    if mode == 'register':
        session.close()
        session_ssh.setup()
    elif mode == 'prepare':
        ensure_unreal(refresh=True)
        print('UE 5.7 실물 관제 모듈 준비 완료')
    elif mode == 'doctor':
        doctor()
    elif mode in ('live', 'web', 'sensor'):
        live(mode, session)
    else:
        raise ValueError('지원하지 않는 실행 모드입니다.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', choices=[m[0] for m in MODES.values()])
    args = parser.parse_args()
    session = OperatorSession()
    try:
        return menu(args.mode, session)
    finally:
        session.close()


def menu(command, session):
    while True:
        mode = command
        if mode is None:
            print('\nAGV · 실물 통신 점검   |   9번 PC 확인 → 6번 최초 등록 → 2번 웹 관제')
            for number, (_, label) in MODES.items():
                print(f'  {number}   {label}')
            choice = input('실행 번호 (0 종료) > ').strip()
            if choice == '0':
                return 0
            if choice not in MODES:
                continue
            mode = MODES[choice][0]
        try:
            execute(mode, session)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, TimeoutError) as exc:
            print(f'실행 중단 · {exc}', file=sys.stderr)
            if command:
                return 1
            continue
        if command:
            return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        print('\n관제 세션을 종료합니다.')
