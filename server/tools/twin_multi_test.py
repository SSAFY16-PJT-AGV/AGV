"""Shared process helpers used by communication tests."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from unittest.mock import patch

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parents[2]
MAP_ID = 'twin-validation-v1'
SERVER_PORT = 8000
HTTP = build_opener(ProxyHandler({}))
BROKER_SCRIPT = r'''
import asyncio
import os
import sys
from amqtt.broker import Broker

async def main():
    broker = Broker({'listeners': {'default': {'type': 'tcp',
                     'bind': '127.0.0.1:' + sys.argv[1]}},
                     'sys_interval': 0, 'auth': {'allow-anonymous': True}})
    await broker.start()
    print('[AGV_ISOLATED_BROKER_READY]:' + str(os.getpid()), flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
'''


def isolated_environment(source):
    result = {}
    for key, value in source.items():
        lower = key.lower()
        if (lower.startswith(('mqtt_', 'agv_sim_', 'agv_twin_')) or
                lower.endswith('_proxy') or lower in ('pythonpath', 'pythonhome')):
            continue
        result[key] = value
    result.update({'NO_PROXY': '127.0.0.1,localhost',
                   'no_proxy': '127.0.0.1,localhost',
                   'PYTHON_DOTENV_DISABLED': '1'})
    return result


def server_environment(source, port, token):
    env = isolated_environment(source)
    env.update({
        'PYTHONPATH': os.pathsep.join([sysconfig.get_paths()['purelib'], str(ROOT)]),
        'MQTT_HOST': '127.0.0.1', 'MQTT_PORT': str(port),
        'AGV_SIM_CONFIG': '', 'AGV_TWIN_WEBSOCKET': '1',
        'AGV_TWIN_ROBOT_ID': '',
        'AGV_TWIN_ROBOT_MAP': json.dumps({'sim-r1': 'AGV_01', 'sim-r2': 'AGV_02'}),
        'AGV_TWIN_UNREAL_TOKEN': token, 'AGV_TWIN_POSE_MAP_ID': MAP_ID,
    })
    return env


def validate_paths(editor, project, ddc):
    editor, project = Path(editor).resolve(), Path(project).resolve()
    ddc = Path(ddc).resolve() if ddc else None
    if not editor.is_file():
        raise ValueError('Unreal Editor 실행 파일을 찾을 수 없습니다.')
    if not project.is_file() or project.suffix.lower() != '.uproject':
        raise ValueError('기존 .uproject 파일을 지정해야 합니다.')
    if ddc is not None and not ddc.is_dir():
        raise ValueError('지정한 DDC 폴더가 존재하지 않습니다.')
    return editor, project, ddc


def stop_process(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for_ready_log(process, log_path, marker, label, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(label + ' exited before its listener was ready')
        try:
            lines = log_path.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            lines = []
        if marker in lines and process.poll() is None:
            return
        time.sleep(0.01)
    raise TimeoutError(label + ' listener did not become ready')


def wait_for_server(process, log_path):
    wait_for_ready_log(process, log_path,
                       'INFO:     Started server process [{}]'.format(process.pid), 'server')
    wait_for_ready_log(process, log_path,
                       'INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)',
                       'server')
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('server exited before MQTT subscription was ready')
        try:
            with HTTP.open('http://127.0.0.1:8000/robots', timeout=1) as response:
                if json.load(response).get('ready') is True and process.poll() is None:
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(0.1)
    raise TimeoutError('server MQTT subscription did not become ready')


def connect_local_publisher(client, port):
    if mqtt.socks is not None:
        proxy = mqtt.socks.get_default_proxy()
        if proxy and proxy[0] is not None:
            raise RuntimeError('global SOCKS proxy is incompatible with an isolated test')
    with patch.dict(os.environ, {'NO_PROXY': '127.0.0.1,localhost',
                                 'no_proxy': '127.0.0.1,localhost'}):
        client.connect('127.0.0.1', port, keepalive=15)
