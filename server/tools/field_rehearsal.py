"""Offline cut-and-restore drill. Real local MQTT and WS, synthetic observations."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import sysconfig
from tempfile import TemporaryDirectory
import time

import paho.mqtt.client as mqtt
from websockets.sync.client import connect

from server.tools.field_session import ROOT, CONFIG, HTTP, server_cmd, server_env, viewer
from server.tools.live_pipeline_demo import _port, _start
from server.tools.pi_control import stop
from server.tools.twin_multi_test import BROKER_SCRIPT, wait_for_ready_log


def status(url):
    with HTTP.open(url + '/field/status', timeout=1) as response:
        return json.load(response)


def wait_until(server, fn, label, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError('시험 관제 종료 · ' + label)
        try:
            if fn():
                return
        except OSError:
            pass
        time.sleep(.15)
    raise TimeoutError('시험 시간 초과 · ' + label)


def read_risk(ws, distance, expected):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        msg = json.loads(ws.recv(timeout=max(.01, deadline-time.monotonic())))
        if msg.get('type') == 'robot.risk':
            data = msg['data']
            if (data['distance_cm'], data['risk'], data['agv_id']) != (distance, expected, 'AGV_01'):
                raise RuntimeError('거리와 위험도 매핑 불일치')
            print(f'  모의 {distance} cm → 위험도 {expected}')
            return
    raise RuntimeError('위험도 패킷 미수신')


def publish(client, distance, color='blue'):
    for topic, obj in (
        ('vision/jetson/drill-one/patch', dict(map_id='mat_ssafy_v3@v0', color=color,
                                               line=True, captured_at=time.time())),
        ('agv/drill-one/risk_sensor', dict(distance_cm=str(distance))),
    ):
        client.publish(topic, json.dumps(obj), qos=1, retain=False).wait_for_publish(2)


def show_risk(port, web, token, server):
    print('모의 위험지도 · 가상 위치와 거리입니다. Unreal 창을 닫으면 종료됩니다.')
    game = viewer(web, token, False)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
    try:
        client.connect('127.0.0.1', port, 10)
        client.loop_start()
        samples = [('blue', 55), ('red', 35), ('yellow', 25), ('skyblue', 15), ('green', 8)]
        step = 0
        while game.poll() is None:
            if server.poll() is not None or (step > 0 and not client.is_connected()):
                raise RuntimeError('격리 시험 서버 연결 종료')
            color, distance = samples[(step // 10) % len(samples)]
            if step % 10 == 0:
                # Synthetic jumps between sites have no intermediate distances.
                # Reset the median filter before moving to the next map cell.
                client.publish('agv/drill-one/risk_sensor', json.dumps({'distance_cm': 'UNKNOWN'}),
                               qos=1, retain=False).wait_for_publish(2)
                print(f'모의 위치 {color} · {distance} cm')
            publish(client, distance, color)
            time.sleep(.4)
            step += 1
    finally:
        client.disconnect()
        client.loop_stop()
        stop(game)


def verify(port, url, ws, server, samples):
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
    client.connect('127.0.0.1', port, 10)
    client.loop_start()
    try:
        publish(client, 'UNKNOWN')
        wait_until(server, lambda: 'UNKNOWN' in status(url)['sensor'], 'UNKNOWN 구분', 3)
        for distance, expected in samples:
            time.sleep(.35)
            publish(client, distance)
            read_risk(ws, distance, expected)
    finally:
        client.disconnect()
        client.loop_stop()


def run(*, show_twin=False):
    print('통신 복구 시험 · 이 PC 내부 전용 · 실제 AGV와 카메라, SSH 연결 없음')
    with TemporaryDirectory(prefix='agv-drill-') as temp, ExitStack() as stack:
        folder = Path(temp)
        config = folder / 'drill.json'
        spec = json.loads(CONFIG.read_text(encoding='utf8'))
        spec.update(map_file=str(ROOT / 'maps/mat_ssafy_v3.json'),
                    route_database='route.db', inventory_database='inventory.db')
        config.write_text(json.dumps(spec), encoding='utf8')
        port, web = _port(), _port()
        while port == web:
            port = _port()
        url = f'http://127.0.0.1:{web}'
        token = secrets.token_urlsafe(32)
        env = server_env({k: v for k, v in os.environ.items()
                          if not k.upper().startswith(('SSH_', 'AGV_', 'MQTT_'))},
                         token, config=config, port=port, robot='drill-one')
        env['AGV_FIELD_DRILL'] = '1'
        def broker(stage):
            log = folder / (stage + '.log')
            process = _start(stack, ['-c', BROKER_SCRIPT, str(port)],
                             dict(env, PYTHONPATH=os.pathsep.join((str(ROOT / '.venv/broker-deps'),
                                                                  sysconfig.get_paths()['purelib']))), log)
            wait_for_ready_log(process, log, f'[AGV_ISOLATED_BROKER_READY]:{process.pid}', stage)
            return process

        server = subprocess.Popen(server_cmd(web), cwd=ROOT, env=env, stdin=subprocess.DEVNULL)
        stack.callback(stop, server)
        wait_until(server, lambda: bool(status(url)), '브로커 없이 관제 시작')
        def online():
            return status(url)['pi'] == 'MQTT 연결됨'
        if online():
            raise RuntimeError('예상치 못한 브로커 연결')
        first = broker('initial')
        wait_until(server, online, 'MQTT 초기 연결')
        with connect(f'ws://127.0.0.1:{web}/ws/digital-twin', proxy=None, origin='http://127.0.0.1',
                     additional_headers={'X-AGV-Twin-Token': token}, open_timeout=4, close_timeout=1) as ws:
            verify(port, url, ws, server, [(55, 0), (35, 25), (25, 50), (15, 75), (8, 100)])
            print('격리 MQTT 종료 · 관제와 WebSocket 유지 확인')
            stop(first)
            wait_until(server, lambda: not online(), '연결 끊김 감지')
            if 'cm' in status(url)['sensor']:
                raise RuntimeError('끊긴 센서의 거리값이 남아 있습니다.')
            broker('restarted')
            wait_until(server, online, '구독 자동 복원')
            verify(port, url, ws, server, [(35, 25)])
        print('통과 · 관제를 재시작하지 않고 MQTT 재연결과 위험도 메시지 수신을 확인했습니다.')
        print('시험 범위 · 로컬 브로커와 관제, 트윈용 WebSocket. 실물 SSH와 초음파는 별도 확인하세요.')
        if show_twin:
            show_risk(port, web, token, server)
