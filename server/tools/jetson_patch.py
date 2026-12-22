"""Run the Jetson's passive line/patch detector and relay observations only."""
import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from dotenv import dotenv_values
import paho.mqtt.client as mqtt

from server.tools.jetson_reader import COLORS
from server.tools.pi_control import ROOT, HOST, TUNNEL


def command(target, size, *, session=False):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*', target or ''):
        raise ValueError('AGV/.env.pi의 JETSON_01_SSH_TARGET 또는 JETSON_02_SSH_TARGET을 확인하세요.')
    bootstrap = ("import sys; data=sys.stdin.buffer.read(%d); "
                 "exec(compile(data, 'jetson_reader.py', 'exec'))" % size)
    args = ['ssh.exe', '-T', '-o', 'StrictHostKeyChecking=ask', '-o',
            'HostKeyAlgorithms=ssh-ed25519', '-o', 'ConnectTimeout=12',
            '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2', target,
            'python3 -Bu -c ' + shlex.quote(bootstrap)]
    if session:
        from server.tools.session_ssh import batch
        args[args.index('StrictHostKeyChecking=ask')] = 'StrictHostKeyChecking=yes'
        return batch(args)
    args[-1] = 'cd "$HOME/AGV" && ' + args[-1]
    return args


def decode(line, stamp, measure=None):
    result = json.loads(line.decode('ascii'))
    if (measure is not None and isinstance(result, dict) and result.get('color') in COLORS
            and type(result.get('line')) is bool and set(result) == {'color', 'line', 'outline'}):
        outline = result.pop('outline')
        if (not isinstance(outline, list) or len(outline) > 32
                or not all(isinstance(p, list) and len(p) == 2 and all(
                    type(n) is int and 0 <= n <= 1000 for n in p) for p in outline)):
            raise ValueError('패치 외곽 좌표를 확인하세요.')
    else:
        outline = []
    if (not isinstance(result, dict) or set(result) != {'color', 'line'}
            or result['color'] not in COLORS + (None,) or type(result['line']) is not bool):
        raise ValueError('Jetson 패치 형식을 확인하세요.')
    if measure is not None:
        offset = measure(result['color'], outline, stamp)
        if result['color'] in measure.headings:
            # An unavailable distance is not a measurement at the node centre.
            result['approach_mm'] = None
            if offset is not None:
                result['approach_mm'], result['lateral_mm'] = offset
                if result['color'] != 'yellow':
                    result['heading_deg'] = measure.headings[result['color']]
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


def relay(ssh, client, robot, report, on_tilt=None, measure=None):
    receive(ssh.stdout, b'AGV_READY', on_tilt)
    topic = 'vision/jetson/' + robot + '/patch'
    report('camera-ready')
    previous = None
    last_range = None
    layout = None
    if measure is not None and len(measure.headings) > 1:
        from server.map_tracking import DisplayMap
        layout = DisplayMap()
    while True:
        start = time.monotonic()
        stamp = time.time()
        ssh.stdin.write(b'RANGE\n' if measure is not None else b'NEXT\n')
        ssh.stdin.flush()
        observation = receive(ssh.stdout, b'AGV_PATCH ')
        if time.monotonic() - start > 0.75:
            report('delay')
            if previous != 'delay':
                print('카메라 응답 지연 · 이전 좌표를 숨깁니다.', flush=True)
                previous = 'delay'
            continue
        sample = decode(observation, stamp, measure)
        if time.monotonic() - start > 0.75:
            continue
        # The MQTT broker can restart while the SSH camera is still healthy.
        # Discard observations during that gap and publish only new frames after
        # reconnection. The MQTT network loop handles the reconnect itself.
        sent = False
        if client.is_connected():
            info = client.publish(topic, json.dumps(sample).encode('ascii'), qos=0, retain=False)
            sent = info.rc == mqtt.MQTT_ERR_SUCCESS
        if not sent:
            report('waiting-mqtt')
            if previous != 'waiting-mqtt':
                print('Pi MQTT 재연결 대기 · 카메라 관측은 유지합니다.', flush=True)
                previous = 'waiting-mqtt'
            last_range = None
            time.sleep(max(0., .16 - (time.monotonic() - start)))
            continue
        color, line = sample['color'], sample['line']
        report('patch' if color else 'line' if line else 'camera-only')
        if layout and color:
            distance = sample.get('approach_mm')
            lateral = sample.get('lateral_mm')
            key = (color, distance is not None)
            if distance is not None:
                if last_range is None or key != last_range[:2] or max(
                        abs(distance - last_range[2]), abs(lateral - last_range[3])) >= 10:
                    print('%s  |  차체 중심 기준 전방 %d mm · 오른쪽 %+d mm · 가정 방향 %d°' %
                          (layout.colors[color], distance, lateral, measure.headings[color]), flush=True)
                    last_range = (*key, distance, lateral)
            elif last_range is None or key != last_range[:2]:
                print('%s  |  거리 확인 중 · 위치 대기' % layout.colors[color], flush=True)
                last_range = (*key, 0, 0)
        else:
            last_range = None
        if previous != (color, line):
            print('Jetson %s  |  선 %s  |  색 패치 %s' %
                  (robot, '검출' if line else '없음', color or '없음'), flush=True)
            previous = color, line
        time.sleep(max(0., .16 - (time.monotonic() - start)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slot', choices=['01', '02'], default='01')
    parser.add_argument('--session', action='store_true', help='상위 실행기가 인증한 SSH 연결로 바로 관측')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--n06-right', action='store_true',
                        help='Jetson 1, fixed camera facing yellow from the right-hand bend only')
    modes.add_argument('--loop-forward', action='store_true',
                       help='Jetson 1, same mount and floor, outer loop N04 -> N05 -> N08 -> N06')
    options = parser.parse_args(argv)
    if options.session and os.name == 'nt' and __name__ == '__main__':
        # The Windows operator sends CTRL_BREAK_EVENT to this console group.
        # Unwind the existing SSH/MQTT cleanup before returning to the menu.
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    slot = options.slot
    if (options.n06_right or options.loop_forward) and slot != '01':
        parser.error('차체 보정은 Jetson 1번 전용입니다.')
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    robot = settings.get('AGV_JETSON_' + slot, 'physical-' + slot[-1])
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', robot or '') or robot.lower().startswith('sim-'):
        raise ValueError('Jetson ID를 확인하세요.')
    if options.n06_right or options.loop_forward:
        from server.tools.session_ssh import range_calibration_matches
        if not range_calibration_matches(settings):
            message = ('거리 보정 대상이 다릅니다. 현장 측정 후 .env.pi의 '
                       'AGV_RANGE_CALIBRATION_TARGET과 AGV_RANGE_CALIBRATION_ROBOT을 확인하세요.')
            if not options.session:
                parser.error(message)
            print(message + ' 패치 중심만 표시합니다.', flush=True)
            options.n06_right = options.loop_forward = False
    source = Path(__file__).with_name('jetson_reader.py').read_bytes()
    if options.session:
        from server.tools.camera_bundle import camera_files, session_reader
        source = session_reader(source, survey=options.n06_right or options.loop_forward)
    args = command(settings.get('JETSON_' + slot + '_SSH_TARGET'), len(source), session=options.session)
    stage = ROOT / '.venv' / ('jetson-' + slot + '.log')
    last = None
    measure = None
    if options.n06_right or options.loop_forward:
        from server.tools.patch_range import RangeSession
        purple = ROOT / 'data' / 'jetson-01-n04.json'
        measure = RangeSession(stage.with_suffix('.range.json'), ROOT / 'data' / 'jetson-01-n06.json',
                               loop_forward=options.loop_forward,
                               purple_reference=purple if purple.is_file() else None)
        print('차체 보정 · 보라 → 초록 → 하늘 → 노랑 → 빨강 → 파랑 → 분홍 → 주황 방향 전용'
              if options.loop_forward else 'N06 보정 · 커브 쪽에서 노랑을 보는 자세 전용')

    def report(name):
        nonlocal last
        if name != last:
            stage.write_text(name + '\n', encoding='ascii')
            last = name

    def on_tilt(angles):
        if measure is not None:
            measure.tilt = angles[0]
        values = ['미확인' if a is None else '%g°' % a for a in angles]
        print('카메라 5번 · 현재 %s · 저장 %s (조회 전용)' % tuple(values), flush=True)
        stage.with_suffix('.tilt').write_text(json.dumps(angles), encoding='ascii')

    report('waiting')
    print('JETANK 패치 관측  | ', args[-2], ' → ', robot, ' → AGV_' + slot)
    print('바퀴와 팔은 움직이지 않습니다. 영상은 저장하거나 전송하지 않습니다.')
    if not options.session:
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
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=True)
    client.reconnect_delay_set(1, 5)
    client.connect_async(HOST, TUNNEL, keepalive=20)
    client.loop_start()
    try:
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as ssh:
            try:
                ssh.stdin.write(source)
                ssh.stdin.flush()
                if options.session:
                    mode = receive(ssh.stdout, b'AGV_CAMERA ')
                    if mode == b'temporary':
                        print('Jetson 팀 설치를 찾지 못해 임시 폴더에서 카메라 검출만 실행합니다.', flush=True)
                        ssh.stdin.write(camera_files(ROOT))
                        ssh.stdin.flush()
                    elif mode != b'installed':
                        raise RuntimeError('Jetson 카메라 준비 응답을 확인하세요.')
                relay(ssh, client, robot, report, on_tilt, measure)
            finally:
                if ssh.poll() is None:
                    try:
                        ssh.stdin.close()
                    except OSError:
                        # The SSH child may have closed its pipe on CTRL_BREAK.
                        # Preserve an active KeyboardInterrupt and still reap it.
                        pass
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
