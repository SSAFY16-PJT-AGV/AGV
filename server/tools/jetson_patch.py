"""Run the Jetson's passive line/patch detector and relay observations only."""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from dotenv import dotenv_values
import paho.mqtt.client as mqtt

from server.tools.jetson_reader import COLORS
from server.tools.pi_control import ROOT, HOST, TUNNEL


def command(target, size):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*', target or ''):
        raise ValueError('AGV/.env.pi의 JETSON_01_SSH_TARGET 또는 JETSON_02_SSH_TARGET을 확인하세요.')
    bootstrap = ("import sys; data=sys.stdin.buffer.read(%d); "
                 "exec(compile(data, 'jetson_reader.py', 'exec'))" % size)
    return ['ssh.exe', '-T', '-o', 'StrictHostKeyChecking=ask', '-o',
            'HostKeyAlgorithms=ssh-ed25519', '-o', 'ConnectTimeout=12',
            '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2', target,
            'cd "$HOME/AGV" && python3 -Bu -c ' + shlex.quote(bootstrap)]


def decode(line, stamp):
    result = json.loads(line.decode('ascii'))
    if (not isinstance(result, dict) or set(result) != {'color', 'line'}
            or result['color'] not in COLORS + (None,) or type(result['line']) is not bool):
        raise ValueError('Jetson 패치 형식을 확인하세요.')
    return dict(result, map_id='mat_ssafy_v3@v0', captured_at=stamp)


def receive(pipe, prefix, on_tilt=None):
    for line in iter(lambda: pipe.readline(1024), b''):
        if on_tilt and line.startswith(b'AGV_TILT '):
            angles = json.loads(line[len(b'AGV_TILT '):].decode('ascii'))
            if isinstance(angles, list) and len(angles) == 2 and all(
                    a is None or type(a) in (int, float) and -360 <= a <= 360 for a in angles):
                on_tilt(angles)
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    raise RuntimeError('SSH 연결이 끝났거나 카메라 응답 시간이 초과됐어요. 다른 카메라 프로그램과 위 오류를 확인하세요.')


def relay(ssh, client, robot, report, on_tilt=None):
    receive(ssh.stdout, b'AGV_READY', on_tilt)
    topic = 'vision/jetson/' + robot + '/patch'
    report('camera-ready')
    previous = None
    while True:
        start = time.monotonic()
        stamp = time.time()
        ssh.stdin.write(b'NEXT\n')
        ssh.stdin.flush()
        sample = decode(receive(ssh.stdout, b'AGV_PATCH '), stamp)
        if time.monotonic() - start > 0.75:
            report('delay')
            if previous != 'delay':
                print('카메라 응답 지연 · 이전 좌표를 숨깁니다.', flush=True)
                previous = 'delay'
            continue
        info = client.publish(topic, json.dumps(sample).encode('ascii'), qos=0, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError('Pi 관제 창과 MQTT 터널 연결을 확인하세요.')
        color, line = sample['color'], sample['line']
        report('patch' if color else 'line' if line else 'camera-only')
        if previous != (color, line):
            print('Jetson %s  |  선 %s  |  색 패치 %s' %
                  (robot, '검출' if line else '없음', color or '없음'), flush=True)
            previous = color, line
        time.sleep(max(0., .16 - (time.monotonic() - start)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slot', choices=['01', '02'], default='01')
    slot = parser.parse_args().slot
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    robot = settings.get('AGV_JETSON_' + slot, 'physical-' + slot[-1])
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', robot or '') or robot.lower().startswith('sim-'):
        raise ValueError('Jetson ID를 확인하세요.')
    source = Path(__file__).with_name('jetson_reader.py').read_bytes()
    args = command(settings.get('JETSON_' + slot + '_SSH_TARGET'), len(source))
    stage = ROOT / '.venv' / ('jetson-' + slot + '.log')
    last = None

    def report(name):
        nonlocal last
        if name != last:
            stage.write_text(name + '\n', encoding='ascii')
            last = name

    def on_tilt(angles):
        values = ['미확인' if a is None else '%g°' % a for a in angles]
        print('카메라 5번 · 현재 %s · 저장 %s (조회 전용)' % tuple(values), flush=True)
        stage.with_suffix('.tilt').write_text(json.dumps(angles), encoding='ascii')

    report('waiting')
    print('JETANK 패치 관측  | ', args[-2], ' → ', robot, ' → AGV_' + slot)
    print('바퀴와 팔은 움직이지 않습니다. 영상은 저장하거나 전송하지 않습니다.')
    print('처음 연결 시 기존 JETANK 탭에서 아래 명령으로 ED25519 지문을 확인하세요.')
    print('ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub')
    print('SHA256 값이 일치할 때만 yes를 입력하세요. 비밀번호는 이 창에서만 입력하세요.')
    print('카메라가 위를 향해도 각도 조회가 가능합니다. Enter로 시작하세요. 종료는 Ctrl+C입니다.', flush=True)
    if os.name == 'nt':
        with open('CONIN$', 'r') as console:
            if not console.readline():
                raise RuntimeError('실행 창에서 시작하세요.')
    else:
        input()
    report('connecting')
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
    client.connect(HOST, TUNNEL, keepalive=20)
    client.loop_start()
    try:
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as ssh:
            try:
                ssh.stdin.write(source)
                ssh.stdin.flush()
                relay(ssh, client, robot, report, on_tilt)
            finally:
                if ssh.poll() is None:
                    ssh.stdin.close()
                    try:
                        ssh.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        ssh.terminate()
    finally:
        client.disconnect()
        client.loop_stop()
        report('stopped')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('JETANK 관측을 중지했어요.')
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
