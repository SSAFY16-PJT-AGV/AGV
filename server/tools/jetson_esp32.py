"""Jetson USB 초음파 센서 한 대의 거리만 읽어 출력하거나 Pi MQTT로 전송합니다."""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time

from dotenv import dotenv_values
import paho.mqtt.client as mqtt

from server.tools.jetson_patch import command
from server.tools.pi_control import ROOT, HOST, TUNNEL


# Streamed in memory to JetPack's Python 3.6. No serial writes or motor access.
READER = r"""
import os, sys, re, json, time, glob, select, signal, termios, fcntl
def report(**info):
    info['sent'] = time.monotonic()
    print("ESP32 " + json.dumps(info), flush=True)
devices = sorted(p for p in glob.glob('/dev/ttyUSB*')+glob.glob('/dev/ttyACM*')
                 if re.fullmatch('/dev/tty(USB|ACM)[0-9]+', p))
if not devices:
    sys.exit('No USB serial device')
if len(devices) > 1:
    sys.exit('Multiple USB serial devices')
port = devices[0]
for item in glob.glob('/proc/[0-9]*/fd/*'):
    try:
        if os.readlink(item) == port:
            sys.exit('USB serial device already in use')
    except OSError:
        pass
fd = os.open(port, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
if hasattr(termios, 'TIOCEXCL'):
    fcntl.ioctl(fd, termios.TIOCEXCL)
saved = termios.tcgetattr(fd)
try:
    attrs = termios.tcgetattr(fd)
    attrs[:6] = [0, 0, termios.CS8|termios.CLOCAL|termios.CREAD, 0,
                 termios.B115200, termios.B115200]
    attrs[6][termios.VMIN] = 0
    attrs[6][termios.VTIME] = 1
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    termios.tcflush(fd, termios.TCIFLUSH)
    report(ports=devices)
    buf = b''
    while True:
        signal.alarm(20)
        if stream:
            time.sleep(.18)
        elif sys.stdin.buffer.readline(8) != b'READ\n':
            break
        stop = time.monotonic()+1.0
        raw = None
        while time.monotonic() < stop:
            if not select.select([fd],[],[],max(0, stop-time.monotonic()))[0]:
                break
            data = os.read(fd,4096)
            if not data:
                raise IOError('ESP32 disconnected')
            buf += data
            if b'\n' in buf:
                rows = buf.split(b'\n')
                raw = rows[-2].strip()
                buf = rows[-1]
                if not select.select([fd],[],[],0)[0]:
                    break
            if len(buf) > 4096:
                buf = b''
        if raw is None:
            report(status='silent')
        elif re.fullmatch(br'(?:[0-9]{1,4}(?:\.[0-9]{1,8})?|UNKNOWN)',raw):
            report(value=raw.decode('ascii'))
        else:
            report(status='unexpected format', length=len(raw))
finally:
    # Unplugging the USB device can also fail the cleanup ioctl. Keep the
    # original read error visible so the operator can tell it disconnected.
    failed = sys.exc_info()[0] is not None
    try:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
    except (termios.error, OSError):
        if not failed:
            raise
    finally:
        os.close(fd)
"""


def receive(stream):
    for line in iter(lambda: stream.readline(1024), b''):
        if line.startswith(b'ESP32 '):
            return json.loads(line[6:])
        if b'USB authorisation' in line:
            print('USB 읽기 인증 · Jetson 비밀번호를 한 번 더 입력하세요.', file=sys.stderr, flush=True)
        elif b'Sorry, try again' in line:
            print('인증 실패 · 터미널에서 다시 입력하세요.', file=sys.stderr, flush=True)
    raise RuntimeError('Jetson USB/SSH 연결이 종료됐습니다.')


def device_error(data):
    error, code = data.get('error'), data.get('errno')
    if error == 'PermissionError' or code in (1, 13):
        return 'USB 읽기 권한이 없습니다. Jetson 로그인 계정의 dialout 그룹과 장치 권한을 확인하세요.'
    if error == 'Multiple USB serial devices':
        return 'USB 직렬 장치가 여러 개입니다. ESP32 한 대만 연결하세요.'
    if error == 'USB serial device already in use' or code in (11, 16):
        return 'USB 사용 중입니다. 다른 센서 실행 창이나 시리얼 모니터를 먼저 닫으세요.'
    if error in ('USB disconnected', 'No USB serial device') or code in (2, 5, 6, 19):
        return 'ESP32 USB 연결이 없습니다. 데이터 케이블과 Jetson의 ttyUSB 또는 ttyACM 장치를 확인하세요.'
    if error == 'USB0 is not a dialout device':
        return 'ttyUSB0의 dialout 그룹을 확인하세요.'
    return 'ESP32 직렬 포트를 읽을 수 없습니다. USB 연결과 장치 권한을 확인하세요.'


def sensor_command(target, *, session=False, stream=False):
    if session and stream:
        raise ValueError('자동 세션에서는 USB 그룹 인증을 사용할 수 없습니다.')
    # Return only a short failure reason. SSH password input stays on the console.
    source = ("""import json,sys
stream = %r
try:
    exec(compile(%r, 'esp32_serial.py', 'exec'))
except Exception as error:
    code = getattr(error, 'errno', None)
    if code is None and error.args and type(error.args[0]) is int:
        code = error.args[0]
    reason = 'USB disconnected' if str(error) == 'ESP32 disconnected' else type(error).__name__
    print('ESP32 '+json.dumps(dict(error=reason,errno=code)),flush=True)
except SystemExit as error:
    print('ESP32 '+json.dumps(dict(error=str(error)[:80])),flush=True)
""" % (stream, READER)).encode('ascii')
    args = command(target, len(source))
    args[-1] = args[-1].removeprefix('cd "$HOME/AGV" && ').replace('jetson_reader.py', 'jetson_esp32.py')
    args[args.index('StrictHostKeyChecking=ask')] = 'StrictHostKeyChecking=yes'
    args[args.index('ConnectTimeout=12')] = 'ConnectTimeout=25'
    args[args.index('ServerAliveInterval=10')] = 'ServerAliveInterval=20'
    args[args.index('ServerAliveCountMax=2')] = 'ServerAliveCountMax=4'
    if session:
        from server.tools.session_ssh import batch
        args = batch(args)
    elif stream:
        # SSH's own console handles authentication. sudo runs as the same
        # unprivileged user, with only the serial group for this process.
        args[args.index('-T')] = '-tt'
        args[-1] = (
            'test "$(id -un)" = jetbot || exit 1; '
            'if test "$(stat -c %G /dev/ttyUSB0)" != dialout; then '
            'echo \'ESP32 {"error":"USB0 is not a dialout device"}\'; exit 1; fi; '
            'test -c /dev/ttyUSB0 && stty -echo && '
            'exec sudo -u jetbot -g dialout -p ' + shlex.quote('USB authorisation\n')
            + ' -- /usr/bin/python3 -I -B -u -c ' + shlex.quote(source.decode('ascii')))
    return args, source


def write_status(stage, fields):
    """Keep diagnostics atomic even if a Windows reader briefly holds the file."""
    tmp = stage.with_suffix('.%s.tmp' % os.getpid())
    content = json.dumps(dict(timestamp=time.time(), **fields))
    try:
        tmp.write_text(content, encoding='ascii')
        for delay in (0, .015, .035, .060):
            if delay:
                time.sleep(delay)
            try:
                tmp.replace(stage)
                return True
            except PermissionError:
                continue
    except OSError:
        pass
    # A failed diagnostic snapshot must never stop serial input or MQTT.
    # Leave the previous timestamp intact so consumers can reject stale data.
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slot', choices=('01', '02'), default='01',
                        help='Use the same physical slot as the camera and Pi observer')
    parser.add_argument('--sensor-only', action='store_true', help='Pi MQTT 없이 거리(cm) 또는 UNKNOWN만 출력')
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument('--session', action='store_true', help='상위 실행기가 인증한 비대화형 SSH 사용')
    auth.add_argument('--usb-group-once', action='store_true', help='대화형 로그인에서만 USB 그룹 권한 요청')
    options = parser.parse_args(argv)
    slot = options.slot
    if slot == '02' and options.usb_group_once:
        parser.error('2번은 등록된 계정의 USB 읽기 권한을 사용하세요.')
    if options.session and slot != os.getenv('AGV_SENSOR_SLOT', '01'):
        parser.error('통합 관제가 선택한 초음파 장비 번호가 다릅니다.')
    stream = options.usb_group_once
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    if options.session and slot == '02':
        target = settings.get('JETSON_02_SSH_TARGET')
        if not target or target != os.getenv('AGV_SENSOR_TARGET') or settings.get('AGV_JETSON_02') != 'physical-2':
            parser.error('2번 전용 인증 세션의 등록 주소와 기체 ID를 확인하세요.')
    robot = settings.get('AGV_JETSON_' + slot, 'physical-' + slot[-1])
    other = '01' if slot == '02' else '02'
    if not options.sensor_only and (not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', robot or '')
                                    or robot.lower().startswith('sim-')
                                    or robot == settings.get('AGV_JETSON_' + other, 'physical-' + other[-1])):
        raise ValueError('AGV_JETSON_' + slot + ' 설정과 중복 ID를 확인하세요.')
    args, source = sensor_command(settings.get('JETSON_' + slot + '_SSH_TARGET'),
                                  session=options.session, stream=stream)
    stage = ROOT / '.venv' / ('esp32-' + slot + '.json')
    status_ok = True

    def update(**fields):
        nonlocal status_ok
        if options.sensor_only or not stage.parent.is_dir():
            return
        ok = write_status(stage, fields)
        if status_ok != ok:
            print('상태 파일 갱신 복구' if ok else '상태 파일 갱신 보류 · 센서 관측은 계속합니다.',
                  file=sys.stderr, flush=True)
        status_ok = ok
    update(status='waiting')
    info = None
    def checked(stream):
        try:
            data = receive(stream)
        except (RuntimeError, OSError, ValueError):
            update(status='SSH or serial stream closed', device=info)
            raise
        if 'error' in data:
            update(status='device error', device=info, reason=data)
            raise RuntimeError(device_error(data))
        return data
    print('Jetson ' + slot + ' · ESP32 초음파 관측 · 바퀴와 팔은 사용하지 않습니다.', file=sys.stderr, flush=True)
    with subprocess.Popen(args, stdin=None if stream else subprocess.PIPE, stdout=subprocess.PIPE) as ssh:
        try:
            if not stream:
                ssh.stdin.write(source)
                ssh.stdin.flush()
            info = checked(ssh.stdout)
            update(status='opening', device=info)
            print('ESP32 연결 ·', info['ports'][0], file=sys.stderr, flush=True)
            client = None
            if not options.sensor_only:
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=True)
                client.reconnect_delay_set(1, 5)
                client.connect_async(HOST, TUNNEL, keepalive=20)
                client.loop_start()
            try:
                last = 0
                offset = None
                last_input = time.monotonic()
                while True:
                    start = time.monotonic()
                    if not stream:
                        ssh.stdin.write(b'READ\n')
                        ssh.stdin.flush()
                    reading = checked(ssh.stdout)
                    age = time.monotonic() - start
                    if stream:
                        dt = time.monotonic() - reading.pop('sent')
                        offset = min(dt, offset) if offset is not None else dt
                        age = max(age, dt - offset)
                    if 'value' in reading:
                        last_input = time.monotonic()  # UNKNOWN is a valid heartbeat.
                    elif time.monotonic() - last_input >= 4:
                        update(status='serial timeout', device=info)
                        raise RuntimeError('ESP32 입력이 4초 이상 없습니다. USB 연결과 115200 baud 설정을 확인하세요.')
                    value = reading.get('value', 'UNKNOWN') if age < 0.8 else 'UNKNOWN'
                    sent = False
                    if client is None:
                        print(value, flush=True)
                    elif client.is_connected():
                        out = client.publish('agv/{}/risk_sensor'.format(robot),
                                             json.dumps({'distance_cm': value}), qos=0, retain=False)
                        sent = out.rc == mqtt.MQTT_ERR_SUCCESS
                    if client is not None and start - last >= 1:
                        state = reading.get('status', 'fresh' if age < .8 else 'delay')
                        update(status=state, device=info, value=value, published=sent, raw=reading)
                        if state == 'fresh' and reading.get('value') == 'UNKNOWN':
                            text = '장치 원문 UNKNOWN · 거리 미확인'
                        elif state == 'fresh':
                            text = value + ' cm'
                        else:
                            text = state + ' · 거리 미확인'
                        print('ESP32', text, 'MQTT' if sent else 'waiting for MQTT', flush=True)
                        last = start
                    if not stream:
                        time.sleep(max(0., .20 - (time.monotonic() - start)))
            finally:
                if client is not None:
                    client.disconnect()
                    client.loop_stop()
        finally:
            if ssh.poll() is None:
                if ssh.stdin is not None:
                    ssh.stdin.close()
                try:
                    ssh.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    ssh.terminate()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (RuntimeError, OSError, ValueError) as error:
        print('ESP32 관측 중단 ·', error, file=sys.stderr, flush=True)
        raise SystemExit(1)
