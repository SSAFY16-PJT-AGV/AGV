"""Relay a Pi HTTP observation to the Pi broker without installing on the Pi."""
import re
import subprocess
import sys
import time

from dotenv import dotenv_values

from server.tools.pi_control import HOST, ROOT, listening, observation_env, ssh_args, stop
from vision.n02_publisher import read_status

HTTP_PORT = 11884
MQTT_PORT = 11885


def command(settings, port):
    if not re.fullmatch('[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
        raise ValueError('카메라 HTTP 포트 번호를 확인하세요.')
    if int(port) in {22, int(settings.get('PI_MQTT_PORT') or '0')}:
        raise ValueError('카메라 HTTP 포트가 필요합니다. SSH와 MQTT 포트는 사용할 수 없습니다.')
    # Both forwarded ports must belong to the same SSH session. The original
    # read-only control tunnel stays independent of this opt-in publisher.
    return ssh_args(settings, mqtt_port=MQTT_PORT, extra_forwards=((HTTP_PORT, int(port)),))


def run():
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    port = settings.get('PI_CAMERA_PORT') or input('N02 카메라 화면의 HTTP 포트 번호를 입력하세요: ').strip()
    args = command(settings, port)
    print('Pi에 SSH로 연결합니다. 기존 N02 인식 결과만 vision/markers/N02로 전송합니다.', flush=True)
    tunnel = subprocess.Popen(args)
    publisher = None
    try:
        while not (listening(tunnel.pid, HTTP_PORT) and listening(tunnel.pid, MQTT_PORT)):
            if tunnel.poll() is not None:
                raise RuntimeError('카메라 터널을 열지 못했습니다. SSH 로그인 및 포트 사용 여부를 확인하세요.')
            time.sleep(.5)
        data = read_status(HTTP_PORT)
        if (not isinstance(data, dict) or type(data.get('online')) is not bool
                or 'markers' not in data or not isinstance(data['markers'], list)
                or 'age_s' not in data):
            raise RuntimeError('N02 /api/status 형식이 확인되지 않아 전송을 시작하지 않았습니다. 카메라 서비스와 포트를 확인하세요.')
        if tunnel.poll() is not None:
            raise RuntimeError('SSH 연결이 종료됐습니다.')
        publisher = subprocess.Popen([sys.executable, '-m', 'vision.n02_publisher',
                                      '--url', f'http://{HOST}:{HTTP_PORT}/api/status',
                                      '--mqtt-port', str(MQTT_PORT)], cwd=ROOT, env=observation_env())
        print('카메라 API 확인 완료 · 창을 열어 두세요. 종료는 Ctrl+C', flush=True)
        while tunnel.poll() is None and publisher.poll() is None:
            time.sleep(.5)
        raise RuntimeError('SSH 또는 카메라 송신기가 종료되었습니다.')
    finally:
        stop(publisher)
        stop(tunnel)


if __name__ == '__main__':
    try:
        run()
    except KeyboardInterrupt:
        print('마커 전송을 중단했습니다.')
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, KeyError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
