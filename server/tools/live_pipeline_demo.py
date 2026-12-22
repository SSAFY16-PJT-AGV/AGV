"""Run the live control server with virtual camera, JETANK and Unreal peer.

The broker, server and peers are separately running local processes. The live
server uses its normal production message handlers and fresh SQLite journals.
Never directs orders to hardware or to an existing broker.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import sysconfig
import time
from urllib.error import URLError

from websockets.sync.client import connect

from server.tools.live_test_broker import start_mosquitto
from server.tools.twin_multi_test import (BROKER_SCRIPT, HTTP, ROOT, isolated_environment,
                                         stop_process, wait_for_ready_log)
from sim.live_demo_network import PRIVATE_NETWORKS


ROBOT_ID = 'physical-test-1'
SCENARIOS = {
    'customer-restock': dict(start='D07', edge='E_D07', source='N02', source_slot=5, source_local='1',
                             destination='N06', destination_slot=21, destination_local='1', product='milk',
                             cameras={'N02': 'demo-n02', 'N06': 'demo-n06'},
                             camera_scenario='customer-milk', twin_scenario='customer-replenishment'),
    'warehouse-sort': dict(start='N01', edge='E12', source='N01', source_slot=2, source_local='2',
                           destination='N03', destination_slot=9, destination_local='1', product='tissue',
                           cameras={'N01': 'demo-n01', 'N03': 'demo-n03'},
                           camera_scenario='warehouse-sort', twin_scenario='warehouse-sort'),
    'warehouse-milk': dict(start='N01', edge='E12', source='N01', source_slot=1, source_local='1',
                           destination='N02', destination_slot=5, destination_local='1', product='milk',
                           cameras={'N01': 'demo-n01', 'N02': 'demo-n02'},
                           camera_scenario='warehouse-milk', twin_scenario='warehouse-milk'),
}


def _port(host='127.0.0.1'):
    with socket.socket() as sock:
        sock.bind((host, 0))
        return sock.getsockname()[1]


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def _get(url):
    with HTTP.open(url, timeout=3) as response:
        return json.load(response)


def _read_n02_vision(web_port, product_count):
    """Verify the existing marker WebSocket against the rendered N02 image."""
    deadline = time.monotonic() + 8
    with connect(f'ws://127.0.0.1:{web_port}/ws/vision/n02', proxy=None,
                 open_timeout=3, close_timeout=1) as peer:
        while time.monotonic() < deadline:
            message = json.loads(peer.recv(timeout=max(0.01, deadline - time.monotonic())))
            data = message['data']
            if message['type'] == 'vision.observation' and data['state'] == 'live':
                if (data['shelf_id'] != 'N02' or data['slots'] != ['ok'] * 4
                        or data['counts'] != [product_count, 0, 0, 0]):
                    raise RuntimeError('legacy N02 markers do not match the camera fixture')
                return message
    raise TimeoutError('legacy N02 WebSocket did not receive a live marker observation')


def _start(stack, args, env, log_path):
    log = stack.enter_context(log_path.open('w', encoding='utf-8'))
    process = subprocess.Popen([getattr(sys, '_base_executable', sys.executable), *args],
                               cwd=ROOT, env=env, stdout=log, stderr=log,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    stack.callback(stop_process, process)
    return process


def _wait(predicate, processes, timeout, description):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for name, process in processes.items():
            if process.poll() is not None:
                raise RuntimeError('{} exited ({}) while waiting for {}'.format(name, process.returncode, description))
        try:
            result = predicate()
            if result:
                return result
        except (OSError, ValueError, URLError):
            pass
        time.sleep(0.1)
    raise TimeoutError('timed out: ' + description)


def _ready_file(path, process):
    try:
        return path.read_text(encoding='utf-8').strip() == str(process.pid)
    except OSError:
        return False


def _summary_state(status):
    return {'mqtt': status['mqtt'], 'error': status.get('last_error'),
            'robots': {rid: None if state is None else
                       {key: state.get(key) for key in ('last_node', 'status', 'order_id', 'carrying', 'task')}
                       for rid, state in status['robots'].items()},
            'jobs': [{key: job.get(key) for key in ('job_id', 'product_type', 'state', 'robot_id', 'reason',
                                                   'source_slot_id', 'destination_slot_id')}
                     for job in status['inventory']['jobs']],
            'routes': [{key: leg.get(key) for key in ('order_id', 'phase', 'state', 'robot')}
                       for leg in status['routes']],
            'claims': status['inventory']['claims']}


def run(out, *, broker_deps=None, timeout=240, speed=3.0, start_delay=0, hold_seconds=0, web_port=None,
        scenario='warehouse-milk', unreal_auth=False, mosquitto=None, openssl=None, broker_host='127.0.0.1'):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    spec = SCENARIOS[scenario]
    if not 0 <= start_delay <= 120 or not 0 <= hold_seconds <= 600 or not 30 <= timeout <= 600:
        raise ValueError('invalid demonstration time limit')
    token = os.environ.get('AGV_TWIN_UNREAL_TOKEN', '') if unreal_auth else ''
    if unreal_auth and not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', token):
        raise ValueError('set a new AGV_TWIN_UNREAL_TOKEN for the isolated Unreal test')
    address = ipaddress.IPv4Address(broker_host)
    if broker_host != '127.0.0.1' and (not mosquitto or not any(address in network for network in PRIVATE_NETWORKS)):
        raise ValueError('LAN test MQTT requires a local private IP and test-owned TLS Mosquitto')
    broker_port = _port(broker_host)
    web_port = web_port or _port()
    while web_port == broker_port:
        broker_port = _port(broker_host)
    url = f'http://127.0.0.1:{web_port}'
    ws_url = f'ws://127.0.0.1:{web_port}/ws/digital-twin'
    config = out / 'live.json'
    inventory = out / 'robot-inventory.json'
    _write(config, {'map_file': str(ROOT / 'maps/mat_ssafy_v3.json'),
                    'inventory_database': 'inventory.sqlite3', 'route_database': 'routes.sqlite3',
                    'robots': {ROBOT_ID: {'start_node': spec['start'], 'incoming_edge': spec['edge'],
                                          'twin_id': 'AGV_01', 'parking_node': 'D07'}},
                    'cameras': spec['cameras'],
                    'dispatch_enabled': True, 'auto_observe': False, 'state_max_age': 10,
                    'inventory_max_age': 60, 'leg_timeout': timeout})
    _write(inventory, {spec['source']: {spec['source_local']: spec['product']}, spec['destination']: {}})
    env = isolated_environment({key: value for key, value in os.environ.items()
                                 if not key.lower().startswith('agv_')})
    site = sysconfig.get_paths()['purelib']
    env.update({'PYTHONPATH': os.pathsep.join((str(ROOT), site)), 'PYTHONUTF8': '1',
                'PYTHONUNBUFFERED': '1', 'MQTT_HOST': broker_host, 'MQTT_PORT': str(broker_port),
                'AGV_LIVE_CONFIG': str(config), 'AGV_LIVE_DEMO': '1', 'AGV_N02_CAMERA': '1', 'AGV_MAP_TRACKING': '1',
                'AGV_JETSON_01': ROBOT_ID, 'PYTHON_DOTENV_DISABLED': '1'})
    broker_env = dict(env)
    twin_env = dict(env)
    if unreal_auth:
        twin_env['AGV_TWIN_UNREAL_TOKEN'] = token
    if broker_deps and not mosquitto:
        broker_deps = Path(broker_deps).resolve()
        if not (broker_deps / 'amqtt').is_dir():
            raise ValueError('invalid isolated aMQTT dependency directory')
        broker_env['PYTHONPATH'] = os.pathsep.join((str(broker_deps), site))
    started = time.monotonic()
    summary = {'mode': 'virtual-camera-virtual-jetank-native-twin-protocol', 'passed': False, 'scenario': scenario,
               'native_origin_auth': unreal_auth,
               'started_at': datetime.now(timezone.utc).isoformat(),
               'broker': f'{broker_host}:{broker_port}', 'broker_type': 'mosquitto' if mosquitto else 'amqtt',
               'mqtt_tls': bool(mosquitto), 'server': url, 'websocket': ws_url,
               'source_slot': spec['source_slot'], 'destination_slot': spec['destination_slot'], 'product_type': spec['product']}
    _write(out / 'run.json', summary)
    try:
        with ExitStack() as stack:
            if mosquitto:
                broker, credentials = start_mosquitto(stack, out, executable=mosquitto, openssl=openssl,
                                                      host=broker_host, port=broker_port, robot=ROBOT_ID,
                                                      shelves=spec['cameras'])
                server_args = ['-m', 'server.tools.direct_control', '--web-port', str(web_port)]
                server_env = {**twin_env, **credentials['controller']}
                robot_env = {**env, **credentials['robot']}
                camera_env = {**env, **credentials['camera']}
                broker_args = ['--broker-host', broker_host, '--broker-tls']
            else:
                broker = _start(stack, ['-c', BROKER_SCRIPT, str(broker_port)], broker_env, out / 'broker.log')
                wait_for_ready_log(broker, out / 'broker.log',
                                   '[AGV_ISOLATED_BROKER_READY]:' + str(broker.pid), 'broker', 30)
                server_args = ['-m', 'uvicorn', 'server.main:app', '--host', '127.0.0.1', '--port', str(web_port),
                               '--workers', '1', '--no-proxy-headers']
                server_env, robot_env, camera_env, broker_args = twin_env, env, env, []
            server = _start(stack, server_args, server_env, out / 'server.log')
            wait_for_ready_log(server, out / 'server.log', 'INFO:     Started server process [{}]'.format(server.pid), 'server', 30)
            wait_for_ready_log(server, out / 'server.log', f'INFO:     Uvicorn running on {url} (Press CTRL+C to quit)', 'server', 30)
            services = {'broker': broker, 'server': server}
            _wait(lambda: _get(url + '/live/status')['mqtt']['ready'], services, 30, 'live MQTT subscription')
            print('중앙 관제 서버 준비됨:', url + '/control/', flush=True)
            probe_args = ['-m', 'sim.live_twin_probe', '--url', ws_url, '--out', str(out / 'twin.json'),
                          '--ready-file', str(out / 'twin.ready'), '--timeout', str(timeout + start_delay + 45),
                          '--scenario', spec['twin_scenario']]
            if unreal_auth:
                probe_args.append('--unreal-origin')
            probe = _start(stack, probe_args, twin_env, out / 'twin.log')
            _wait(lambda: _ready_file(out / 'twin.ready', probe), {**services, 'twin': probe}, 20, 'Unreal protocol WebSocket')
            robot = _start(stack, ['-m', 'sim.live_replenishment_robot', '--port', str(broker_port),
                                   '--robot-id', ROBOT_ID, '--start', spec['start'], '--incoming-edge', spec['edge'],
                                   '--inventory', str(inventory), '--out', str(out / 'robot'),
                                   '--max-time', str(timeout + start_delay + hold_seconds + 90), '--speed', str(speed),
                                   '--stop-file', str(out / 'robot.stop'), *broker_args], robot_env, out / 'robot.log')
            _wait(lambda: bool(_get(url + '/live/status')['robots'].get(ROBOT_ID)),
                  {**services, 'robot': robot, 'twin': probe}, 45, 'virtual JETANK real MQTT state')
            if start_delay:
                print(f'{start_delay}초 뒤 재고 관측을 시작합니다. 관제 웹과 Unreal을 연결하세요.', flush=True)
                observation_start = time.monotonic() + start_delay
                _wait(lambda: time.monotonic() >= observation_start, {**services, 'robot': robot, 'twin': probe},
                      start_delay + 2, 'start of observations')
            camera = _start(stack, ['-m', 'vision.live_demo_camera', '--mqtt-port', str(broker_port),
                                    '--robot-id', ROBOT_ID, '--isolated-test-broker', '--scenario', spec['camera_scenario'],
                                    *broker_args], camera_env, out / 'camera.log')
            summary['processes'] = {'broker': broker.pid, 'server': server.pid, 'robot': robot.pid,
                                    'camera': camera.pid, 'twin': probe.pid}
            _write(out / 'run.json', summary)
            if 'N02' in spec['cameras']:
                n02 = _read_n02_vision(web_port, int(spec['source'] == 'N02'))
                _write(out / 'legacy-vision.json', n02)
                summary['legacy_vision'] = n02
            deadline = time.monotonic() + timeout
            previous = None
            final = None
            with (out / 'status-timeline.jsonl').open('w', encoding='utf-8') as trace:
                while time.monotonic() < deadline:
                    for name, process in {**services, 'robot': robot}.items():
                        if process.poll() is not None:
                            raise RuntimeError(f'{name} exited before completion ({process.returncode})')
                    for name, process in {'camera': camera, 'twin': probe}.items():
                        if process.poll() not in (None, 0):
                            raise RuntimeError(f'{name} failed ({process.returncode})')
                    final = _get(url + '/live/status')
                    state = _summary_state(final)
                    if state != previous:
                        trace.write(json.dumps({'elapsed': round(time.monotonic() - started, 2), **state},
                                               ensure_ascii=False, allow_nan=False) + '\n')
                        trace.flush()
                        if previous is None or state['jobs'] != previous['jobs']:
                            print('작업:', state['jobs'], flush=True)
                        previous = state
                    jobs = final['inventory']['jobs']
                    if any(job['state'] == 'unknown' for job in jobs):
                        _write(out / 'final-status.json', final)
                        _write(out / 'control-status.json', _get(url + '/control/status'))
                        raise RuntimeError('server preserved an uncertain physical job')
                    if (len(jobs) == 1 and jobs[0]['state'] == 'completed' and not final['routes']
                            and not final['inventory']['claims'] and probe.poll() == 0 and camera.poll() == 0):
                        break
                    time.sleep(0.25)
                else:
                    if final is not None:
                        _write(out / 'final-status.json', final)
                    raise TimeoutError('replenishment pipeline did not complete')
            _write(out / 'final-status.json', final)
            _write(out / 'control-status.json', _get(url + '/control/status'))
            stock = {row['slot_id']: row for row in final['inventory']['slots']}
            job = final['inventory']['jobs'][0]
            source, destination = stock[spec['source_slot']], stock[spec['destination_slot']]
            if not (job['source_slot_id'] == spec['source_slot'] and job['destination_slot_id'] == spec['destination_slot']
                    and job['product_type'] == spec['product'] and source['observed_state'] == 'empty'
                    and destination['observed_state'] == 'occupied' and destination['observed_product_type'] == spec['product']):
                raise RuntimeError('completed order and inventory do not agree')
            world = _wait(lambda: (value if (value := json.loads((out / 'robot/world.json').read_text(encoding='utf-8')))
                                  and value['inventory'].get(spec['source'], {}).get(spec['source_local']) is None
                                  and value['inventory'].get(spec['destination'], {}).get(spec['destination_local']) == spec['product']
                                  and value['carrying'] is None else None),
                          {**services, 'robot': robot}, 10, 'virtual warehouse matching the actual inventory journal')
            camera_result = json.loads((out / 'camera.log').read_text(encoding='utf-8'))
            if (camera_result['pickup_order'] != job['pickup_order_id']
                    or not all(camera_result['frames'].get(shelf, 0) > 0 for shelf in spec['cameras'])):
                raise RuntimeError('camera did not observe the completed pickup order')
            summary.update(elapsed_seconds=round(time.monotonic() - started, 2),
                           job=job, source=source, destination=destination,
                           camera=camera_result,
                           route_count=len(final['routes']), slot_claim_count=len(final['inventory']['claims']),
                           virtual_warehouse=world, twin=json.loads((out / 'twin.json').read_text(encoding='utf-8')))
            _write(out / 'run.json', summary)
            print('작업·재고·WebSocket 결과 일치 ·', url + '/control/', flush=True)
            if hold_seconds:
                print(f'{hold_seconds}초 동안 관제 서버를 유지합니다.', flush=True)
                time.sleep(hold_seconds)
            (out / 'robot.stop').write_text('complete\n', encoding='ascii')
            if robot.wait(timeout=15) != 0:
                raise RuntimeError('virtual robot did not finish cleanly')
            robot_result = json.loads((out / 'robot/result.json').read_text(encoding='utf-8'))
            if (robot_result['finish_reason'] != 'peer_finished'
                    or [(task['action'], task['result']) for task in robot_result['tasks']]
                       != [('load', 'done'), ('unload', 'done')]):
                raise RuntimeError('virtual robot task result differs from the central record')
            summary['virtual_robot_result'] = robot_result
            summary.update(passed=True, finished_at=datetime.now(timezone.utc).isoformat())
            _write(out / 'run.json', summary)
            print('통합 검증 성공', flush=True)
    except (Exception, KeyboardInterrupt) as error:
        summary.update(passed=False, error=str(error) or type(error).__name__,
                       finished_at=datetime.now(timezone.utc).isoformat(),
                       elapsed_seconds=round(time.monotonic() - started, 2))
        _write(out / 'run.json', summary)
        raise
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=None)
    parser.add_argument('--broker-deps', type=Path, default=None)
    parser.add_argument('--mosquitto-exe', type=Path, help='run the demo with a private TLS/ACL Mosquitto broker')
    parser.add_argument('--openssl-exe', type=Path, help='OpenSSL used to create a temporary test certificate')
    parser.add_argument('--broker-host', default='127.0.0.1', help='local interface IP for the test-owned broker')
    parser.add_argument('--timeout', type=int, default=240)
    parser.add_argument('--speed', type=float, default=3.0)
    parser.add_argument('--start-delay', type=int, default=0)
    parser.add_argument('--hold-seconds', type=int, default=0)
    parser.add_argument('--web-port', type=int, default=None)
    parser.add_argument('--scenario', choices=sorted(SCENARIOS), default='warehouse-milk')
    parser.add_argument('--unreal-auth', action='store_true', help='enable the test Unreal origin/token handshake')
    args = parser.parse_args()
    out = args.out or ROOT / 'data' / ('live-demo-' + time.strftime('%Y%m%d-%H%M%S'))
    broker_deps = args.broker_deps or (ROOT / '.venv/broker-deps' if (ROOT / '.venv/broker-deps/amqtt').is_dir() else None)
    print('검증 로그:', out.resolve(), flush=True)
    run(out, broker_deps=broker_deps, timeout=args.timeout, speed=args.speed,
        start_delay=args.start_delay, hold_seconds=args.hold_seconds,
        web_port=args.web_port, scenario=args.scenario, unreal_auth=args.unreal_auth,
        mosquitto=args.mosquitto_exe, openssl=args.openssl_exe, broker_host=args.broker_host)


if __name__ == '__main__':
    main()
