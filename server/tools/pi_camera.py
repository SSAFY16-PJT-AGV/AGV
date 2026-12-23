"""Start one foreground N02 camera publisher in a temporary directory over SSH."""
import argparse
import io
import os
import shlex
import subprocess
import sys
import time
import zipfile

from dotenv import dotenv_values

from server.tools.pi_control import ROOT, ssh_args


# The Pi receives only the listed source files and explicitly requested wheels.
MODULES = ('agv/perception/aruco.py', 'vision/n02_camera.py', 'vision/n02_publisher.py', 'vision/shelf_inventory.py',
           'vision/pi_runtime.py', 'vision/pi_wheels.py')


def bundle():
    out = io.BytesIO()
    with zipfile.ZipFile(out, mode='w', compression=zipfile.ZIP_DEFLATED) as archive:
        for package in ('agv', 'agv/perception', 'vision'):
            archive.writestr(package + '/__init__.py', '')
        for path in MODULES:
            archive.write(ROOT / path, path)
        archive.writestr('__main__.py', 'from vision.n02_camera import main\nmain()\n')
    return out.getvalue()


REMOTE = """import pathlib, shutil, subprocess, sys, sysconfig, tempfile, time
if '--reference-out' not in sys.argv[3:] and not shutil.which('mosquitto_pub'):
    sys.exit('N02: mosquitto_pub is missing')
with tempfile.TemporaryDirectory(prefix='n02-') as folder:
    path = pathlib.Path(folder) / 'camera.pyz'
    payload = sys.stdin.buffer.read(int(sys.argv[1]))
    if len(payload) != int(sys.argv[1]):
        sys.exit('N02: incomplete file transfer')
    path.write_bytes(payload)
    sys.path.insert(0, str(path))
    from vision.pi_runtime import choose_python, clock_base, read_wheels
    from vision.n02_camera import camera_device
    device = (sys.argv[sys.argv.index('--device')+1] if '--device' in sys.argv[3:]
              else camera_device(preview='--preview' in sys.argv[3:]))
    print('N02 device:', device, flush=True)
    def receive_wheels():
        platform = sysconfig.get_platform()
        print('N02 platform:', platform, sys.version.split()[0], flush=True)
        if platform != 'linux-aarch64' or sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
            sys.exit('N02: this offline kit requires 64-bit Raspberry Pi OS and Python 3.13')
        print('N02 REQUEST WHEELS', flush=True)
        return read_wheels(folder, sys.stdin.buffer)
    python = choose_python(install='--setup' in sys.argv[3:], receive_wheels=receive_wheels)
    print('N02 Python:', python, flush=True)
    def read_pc_time():
        print('N02 REQUEST TIME', flush=True)
        return sys.stdin.buffer.readline(48)
    base = clock_base(read_pc_time, time.monotonic)
    print('N02 Pi clock difference (s):', round(time.time()-time.monotonic()-base, 1), flush=True)
    args = [str(python), '-B', '-u', str(path), '--device', str(device)]
    if '--reference-out' in sys.argv[3:]:
        args.extend(['--reference-out', sys.argv[sys.argv.index('--reference-out')+1]])
    else:
        args.extend(['--start', '--mqtt-port', sys.argv[2], '--clock-base', str(base)])
    if '--products' in sys.argv[3:]:
        args.append('--products')
    if '--preview' in sys.argv[3:]:
        args.extend(['--preview', '--mqtt-host', '127.0.0.1'])
    if '--reference-out' not in sys.argv[3:] and '--inventory-config' in sys.argv[3:]:
        index = sys.argv.index('--inventory-config')
        args.extend(['--inventory-config', sys.argv[index + 1]])
    sys.exit(subprocess.call(args))
"""


def command(settings, size, setup=False, reference_out=None, products=False, preview=False):
    target = ssh_args(settings)[-1]
    port = int(settings['PI_MQTT_PORT'])
    if products and reference_out is not None:
        raise ValueError('--products and --reference-out are separate modes')
    if preview and (not products or setup):
        raise ValueError('--preview requires --products without --setup')
    inventory = None if products else settings.get('PI_INVENTORY_CONFIG')
    device = settings.get('PI_CAMERA_DEVICE')
    if reference_out is not None and not reference_out.startswith('/'):
        raise ValueError('Pi reference image path must be absolute')
    return ['ssh.exe', '-T', '-o', 'ClearAllForwardings=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', 'ConnectTimeout=10',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
            target, 'python3 -u -c ' + shlex.quote(REMOTE) + ' %d %d' % (size, port)
            + (' --setup' if setup else '')
            + (' --products' if products else '')
            + (' --preview' if preview else '')
            + (' --device ' + shlex.quote(device) if device else '')
            + (' --inventory-config ' + shlex.quote(inventory) if inventory and not reference_out else '')
            + (' --reference-out ' + shlex.quote(reference_out) if reference_out else '')]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--setup', action='store_true')
    parser.add_argument('--preview', action='store_true', help='display shelf and product markers over camera SSH')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--reference-out')
    mode.add_argument('--products', action='store_true', help='count product markers only, without inventory updates')
    options = parser.parse_args(argv)
    if options.preview:
        if not options.products or options.setup:
            parser.error('--preview requires --products without --setup')
        from server.tools.pi_preview import preview_lines
    data = bundle()
    setup = options.setup
    args = command(dotenv_values(ROOT / '.env.pi', interpolate=False), len(data), setup, options.reference_out,
                   products=options.products, preview=options.preview)
    # Only fixed local progress words go into this file, never SSH input/output.
    progress = ROOT / '.venv' / 'n02-startup.log'
    progress.write_text('waiting-for-enter\n', encoding='ascii')
    print('N02 선반 카메라 · Pi USB 직접 연결')
    if options.reference_out:
        print('비어 있는 실제 선반 참조 사진 한 장을 Pi의 지정 경로에 저장합니다.')
    elif options.products:
        print('상품 마커 30~33번은 같은 번호도 각각 셉니다. 실제 선반 재고는 변경하지 않습니다.')
        if options.preview:
            print('선반 칸 마커 1~24번을 함께 인식합니다. 화면에서 파랑은 선반 칸, 초록은 상품입니다.')
            print('영상은 SSH로 이 PC에서만 표시합니다. 관제 웹의 카메라 미리보기는 먼저 닫아 주세요.')
            print('Esc 또는 미리보기 창 닫기로 카메라만 종료할 수 있습니다.')
    else:
        print('Pi의 C270을 켜고 마커 검출 결과만 MQTT로 보냅니다. 사진과 영상은 저장하거나 보내지 않습니다.')
    print('기존 관제 창은 그대로 두세요. 종료하려면 이 창에서 Ctrl+C를 누르세요.')
    if setup:
        print('필요하면 검증한 설치 파일을 보내 Pi 전용 환경에 NumPy와 OpenCV를 오프라인 설치합니다.')
        print('기존 가상환경과 시스템 Python은 변경하지 않습니다. 취소는 Ctrl+C입니다.')
    print('촬영 범위를 확인한 뒤 진행하려면 Enter를 누르고 Pi 비밀번호를 입력하세요.', flush=True)
    if os.name == 'nt':
        with open('CONIN$', 'r') as console:
            if not console.readline():
                raise RuntimeError('카메라 실행 파일을 직접 열어 주세요.')
    else:
        input()
    progress.write_text('connecting\n', encoding='ascii')
    # Native OpenSSH owns the password prompt on the console. Only the zip goes to stdin.
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as ssh:
        try:
            ssh.stdin.write(data)
            ssh.stdin.flush()
            last_stage = ''
            sent_wheels = False
            clock_requests = 0
            for line in (preview_lines(ssh.stdout) if options.preview else ssh.stdout):
                if line.strip() == b'N02 REQUEST WHEELS' and setup and not sent_wheels:
                    from vision.pi_wheels import WHEELS, verify
                    sent_wheels = True
                    progress.write_text('sending-wheels\n', encoding='ascii')
                    print('오프라인 설치 파일 전송 중 · 약 47 MB', flush=True)
                    for name in WHEELS:
                        path = ROOT / '.venv' / 'n02-wheels' / name
                        verify(path)
                        with path.open('rb') as wheel:
                            while block := wheel.read(256 * 1024):
                                ssh.stdin.write(block)
                        ssh.stdin.flush()
                    continue
                if line.strip() == b'N02 REQUEST TIME' and clock_requests < 3:
                    clock_requests += 1
                    ssh.stdin.write(('%.6f\n' % time.time()).encode('ascii'))
                    ssh.stdin.flush()
                    if clock_requests == 3:
                        ssh.stdin.close()
                    continue
                for marker, stage in [(b'N02 device:', 'camera-found'),
                                      (b'N02: preparing', 'installing'),
                                      (b'N02 Python:', 'runtime-found'),
                                      (b'| published |', 'published')]:
                    if marker in line and stage != last_stage:
                        progress.write_text(stage + '\n', encoding='ascii')
                        last_stage = stage
                print(line.decode('utf-8', 'replace').rstrip(), flush=True)
            code = ssh.wait()
            progress.write_text('%s ssh-exit %d\n' % (last_stage, code), encoding='ascii')
            return code
        except BaseException:
            if ssh.poll() is None:
                ssh.terminate()
            raise


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print('N02 송신을 중지했습니다.')
    except (OSError, RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
