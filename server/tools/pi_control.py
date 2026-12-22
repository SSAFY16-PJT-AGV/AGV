"""Windows launcher for observing an existing loopback MQTT broker over SSH."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import sysconfig
import time
from urllib.request import ProxyHandler, build_opener

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
HOST = '127.0.0.1'
TUNNEL = 11883
WEB = 8788


def ssh_args(settings, *, mqtt_port=TUNNEL, extra_forwards=()):
    target = settings.get('PI_SSH_TARGET') or ''
    port = settings.get('PI_MQTT_PORT') or ''
    if not re.fullmatch(r'[A-Za-z0-9_][\w.-]*@[A-Za-z0-9][A-Za-z0-9.-]*', target, re.ASCII):
        raise ValueError('.env.pi의 PI_SSH_TARGET에 사용자@호스트를 설정하세요.')
    if not re.fullmatch('[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
        raise ValueError('.env.pi의 PI_MQTT_PORT를 확인하세요.')
    args = ['ssh.exe', '-NT', '-o', 'ExitOnForwardFailure=yes',
            '-o', 'HostKeyAlgorithms=ssh-ed25519',
            '-o', 'StrictHostKeyChecking=ask', '-o', 'ConnectTimeout=10',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3']
    for local, remote in ((mqtt_port, int(port)), *extra_forwards):
        if not all(type(p) is int and 1 <= p <= 65535 for p in (local, remote)):
            raise ValueError('SSH 터널 포트 번호를 확인하세요.')
        args.extend(['-L', f'{HOST}:{local}:{HOST}:{remote}'])
    return args + [target]


def observation_env():
    # Do not inherit simulation, broker credentials, or auto-loaded project settings.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(('AGV_', 'MQTT_')) and not k.lower().endswith('_proxy')}
    if 'AGV_OBSERVATION_API_TOKEN' in os.environ:
        env['AGV_OBSERVATION_API_TOKEN'] = os.environ['AGV_OBSERVATION_API_TOKEN']
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    if os.getenv('AGV_RISK_PHYSICAL', settings.get('AGV_RISK_PHYSICAL')) == '1':
        env['AGV_RISK_PHYSICAL'] = '1'
    for name in ('AGV_JETSON_01', 'AGV_JETSON_02'):
        if settings.get(name):
            env[name] = settings[name]
    env.update(PYTHONPATH=sysconfig.get_paths()['purelib'], PYTHON_DOTENV_DISABLED='1',
               MQTT_HOST=HOST, MQTT_PORT=str(TUNNEL), AGV_N02_CAMERA='1', AGV_MAP_TRACKING='1',
               AGV_PASSIVE_PATCH='1', NO_PROXY='127.0.0.1,localhost')
    return env


def check_ports():
    for port in (TUNNEL, WEB):
        with socket.socket() as probe:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind((HOST, port))
            except OSError as exc:
                raise RuntimeError(f'로컬 {port} 포트를 열 수 없습니다. 이미 실행 중인지 확인하세요.') from exc


def listening(pid, port):
    # A listener from another session must never be mistaken for this tunnel.
    lines = subprocess.check_output(['netstat.exe', '-ano', '-p', 'tcp'],
                                    creationflags=subprocess.CREATE_NO_WINDOW).splitlines()
    address = f'{HOST}:{port}'.encode()
    return any(len(fields) == 5 and fields[1] == address and fields[2] == b'0.0.0.0:0'
               and fields[-1] == str(pid).encode() for fields in map(bytes.split, lines))


def stop(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run(live=False, *, on_ready=None):
    args = ssh_args(dotenv_values(ROOT / '.env.pi', interpolate=False))
    check_ports()
    print('Pi MQTT 관제 · 실물 통합    ' if live else 'Pi MQTT 관제 · 조회 전용    ', args[-1], flush=True)
    print('처음 연결하면 기존 MobaXterm 터미널에서 아래 명령으로 장비 지문을 확인하세요.')
    print('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
    print('ED25519 지문이 일치할 때만 yes를 입력하세요. 비밀번호는 이 창에서만 입력하세요.', flush=True)
    server = None
    tunnel = subprocess.Popen(args)
    try:
        while not listening(tunnel.pid, TUNNEL):
            if tunnel.poll() is not None:
                raise RuntimeError('SSH 연결에 실패했습니다. 장비 주소와 로그인 상태를 확인하세요.')
            time.sleep(0.6)
        print('SSH 연결됨 · MQTT 구독 확인 중', flush=True)
        env = observation_env()
        if live:
            settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
            config = os.getenv('AGV_LIVE_CONFIG') or settings.get('AGV_LIVE_CONFIG')
            if not config or not (ROOT / config).is_file():
                raise ValueError('실물 관제용 AGV_LIVE_CONFIG 파일을 설정하세요.')
            env['AGV_LIVE_CONFIG'] = str((ROOT / config).resolve())
            env['AGV_JETSON_CHECK_FILE'] = str(ROOT / 'data/jetson-order-check.json')
            for key in ('MQTT_USERNAME', 'MQTT_PASSWORD', 'MQTT_TLS_CA', 'AGV_TWIN_UNREAL_TOKEN'):
                if key in os.environ:
                    env[key] = os.environ[key]
                elif settings.get(key) is not None:
                    env[key] = settings[key]
        # Use the actual interpreter PID, not the Windows venv redirector PID.
        server = subprocess.Popen([getattr(sys, '_base_executable', sys.executable),
                                   '-m', 'uvicorn', 'server.main:app',
                                   '--host', HOST, '--port', str(WEB), '--no-proxy-headers',
                                   '--no-access-log'], cwd=ROOT, env=env)
        url = f'http://{HOST}:{WEB}/control/'
        http = build_opener(ProxyHandler({}))
        deadline = time.monotonic() + 25
        while tunnel.poll() is None and server.poll() is None:
            if time.monotonic() > deadline:
                raise RuntimeError('MQTT 구독이 확인되지 않았습니다. Pi의 Mosquitto와 접근 권한을 확인하세요.')
            if listening(server.pid, WEB):
                if 'AGV_OBSERVATION_API_TOKEN' in env:
                    print('관제 웹에서 관측 토큰을 입력한 뒤 구독 상태를 확인하세요.')
                    break
                try:
                    with http.open(url + 'status', timeout=2) as response:
                        state = json.load(response)
                except OSError:
                    time.sleep(0.5)
                    continue
                if state['connected'] and state['ready']:
                    print('MQTT 구독 중 · 로봇의 상태 발행 여부는 관제 웹에서 확인하세요.')
                    break
            time.sleep(0.5)
        else:
            raise RuntimeError('SSH 또는 관제 서버가 종료되었습니다.')
        print(url, '  이 창을 유지하세요. 종료는 Ctrl+C', flush=True)
        if on_ready:
            on_ready()
        while tunnel.poll() is None and server.poll() is None:
            time.sleep(0.5)
        raise RuntimeError('SSH 또는 관제 서버가 종료되었습니다. 연결 상태를 확인하고 다시 실행하세요.')
    finally:
        stop(server)
        stop(tunnel)


if __name__ == '__main__':
    try:
        if sys.argv[1:] not in ([], ['--live']):
            raise ValueError('지원하는 옵션: --live')
        run(live=sys.argv[1:] == ['--live'])
    except KeyboardInterrupt:
        print('관제 연결을 종료했습니다.')
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
