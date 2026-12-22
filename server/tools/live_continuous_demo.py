"""Verify continuous automatic replenishment and shipping with only one N02 camera.

The camera renders frames from the virtual warehouse and classifies actual ArUco
images. The physical MQTT contract, live server, and virtual robot run normally
on a fresh test-owned broker, which defaults to loopback. No device or existing
broker is contacted.
"""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sysconfig
import threading
import time
from urllib.request import getproxies, proxy_bypass

import paho.mqtt.client as mqtt
from websockets.sync.client import connect

from server.physical_evidence_observer import require_direct_mqtt_client
from server.tools.live_pipeline_demo import (
    ROBOT_ID, _get, _port, _start, _summary_state, _wait, _write,
)
from server.tools.live_test_broker import start_mosquitto
from server.tools.twin_multi_test import BROKER_SCRIPT, ROOT, isolated_environment, wait_for_ready_log
from sim.live_demo_network import PRIVATE_NETWORKS, isolated_mqtt_settings
from sim.live_twin_probe import LiveTwinProbe
from vision.live_demo_camera import ShelfCameraFixture


EXPECTED_JOBS = [(1, 5, 'replenishment'), (5, 21, 'shipment')]
EXPECTED_ACTIONS = [('grab', 'SHELF_INPUT', 0), ('place', 'SHELF_MILK', 0),
                    ('grab', 'SHELF_MILK', 0), ('place', 'SHELF_CUSTOMER', 0)]
START_NODE, INCOMING_EDGE = 'N07', 'E11'


class ContinuousTwinProbe:
    """Verify two stock transfers using the same native Unreal scenario probe."""
    def __init__(self):
        self.current = LiveTwinProbe(scenario='warehouse-milk')
        self.completed = []
        self.observed_slots = {}

    @property
    def complete(self):
        return len(self.completed) == 2

    def accept(self, raw, message):
        if self.complete:
            return
        if message['type'] == 'shelf.inventory':
            data = message['data']
            self.observed_slots[data['shelf_id'], data['slot_index']] = raw
        self.current.accept(raw)
        if not self.current.complete:
            return
        self.completed.append(self.current.summary())
        if not self.complete:
            self.current = LiveTwinProbe(scenario='customer-replenishment')
            # The next job starts from actual previous stock observations,
            # even if the server emits no unchanged inventory row twice.
            for previous in self.observed_slots.values():
                self.current.accept(previous)


class ContinuousCamera:
    """Publish a new calibrated N02 capture when the virtual warehouse is readable."""
    def __init__(self, stack, port, out, connection):
        self.world_path = out / 'robot/world.json'
        self.log = stack.enter_context((out / 'camera.jsonl').open('w', encoding='utf-8'))
        self.fixture = ShelfCameraFixture('N02', 'demo-n02', scenario='customer-milk')
        self.empty_image = self.fixture.reference.copy()
        self.occupied_image = self.fixture.image.copy()
        self.counts = dict(empty=0, occupied=0, unknown=0)
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311,
                                  client_id='continuous-camera-test', reconnect_on_failure=False)
        connected = threading.Event()
        self.client.on_connect = lambda _c, _u, _f, reason, _p: connected.set() if not reason.is_failure else None
        if connection['username']:
            self.client.username_pw_set(connection['username'], connection['password'])
            self.client.tls_set(ca_certs=connection['tls_ca'])
        require_direct_mqtt_client(self.client)
        if mqtt.socks is not None and getproxies().get('mqtt') and not proxy_bypass(connection['host']):
            raise RuntimeError('continuous demo requires direct MQTT access to the test-owned broker')
        self.client.connect(connection['host'], port, keepalive=15)
        stack.callback(self._stop)
        self.client.loop_start()
        if not connected.wait(3):
            raise RuntimeError('continuous camera did not connect')

    def _stop(self):
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()

    def _publish(self, topic, payload):
        info = self.client.publish(topic, json.dumps(payload, allow_nan=False), qos=1, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError('camera publication failed')
        info.wait_for_publish(timeout=3)
        if not info.is_published():
            raise RuntimeError('camera publication PUBACK missing')

    def world(self):
        return json.loads(self.world_path.read_text(encoding='utf-8'))

    def capture(self):
        try:
            world = self.world()
        except (OSError, ValueError):
            # A transient file read is not a fresh image of a known shelf.
            return
        occupied = world['inventory'].get('N02', {}).get('1') == 'milk'
        self.fixture.image = self.occupied_image if occupied else self.empty_image
        frame, diagnostic = self.fixture.capture_bundle()
        self._publish(*diagnostic)
        self._publish('vision/shelf/N02', frame)
        self.counts[frame['slots'][0]['state']] += 1
        self.log.write(json.dumps(frame, ensure_ascii=False) + '\n')
        self.log.flush()


def _verify(out, final, messages, camera, jobs, probe):
    actions = [message['data'] for message in messages if message['type'] == 'robot.action']
    if [(action['action'], action['shelf_id'], action['slot_index']) for action in actions] != EXPECTED_ACTIONS:
        raise RuntimeError('continuous Twin actions differ from the verified orders')
    if any(action['product_type'] != 'Milk' or action['agv_id'] != 'AGV_01' for action in actions):
        raise RuntimeError('continuous Twin robot or product differs')
    if [(job['source_slot_id'], job['destination_slot_id'], job['kind']) for job in jobs] != EXPECTED_JOBS:
        raise RuntimeError('continuous inventory jobs differ from both intended shipments')
    slots = final['inventory']['slots']
    world = camera.world()
    if (final['inventory']['claims'] or slots[0]['observed_state'] != 'empty'
            or slots[4]['state'] != 'empty' or not slots[4]['fresh'] or slots[4]['observer'] != 'camera:demo-n02'
            or slots[20]['state'] != 'occupied' or slots[20]['product_type'] != 'milk'
            or any(world['inventory'].get(shelf, {}) for shelf in ('N01', 'N02'))
            or world['inventory'].get('N06', {}) != {'1': 'milk'} or world['carrying'] is not None
            or not camera.counts['occupied'] or not camera.counts['empty']):
        raise RuntimeError('continuous camera, virtual warehouse and committed inventory differ')
    with closing(sqlite3.connect(out / 'routes.sqlite3')) as db:
        legs = [dict(order_id=row[0], job_id=row[1], phase=row[2], state=row[3], order=json.loads(row[4]))
                for row in db.execute('SELECT order_id,job_id,phase,state,route FROM live_legs ORDER BY created')]
        inbox = [dict(kind=row[0], event_id=row[1], payload=json.loads(row[2]))
                 for row in db.execute('SELECT kind,event_id,payload FROM live_inbox ORDER BY rowid')]
    job_ids = {job['job_id'] for job in jobs}
    job_routes = [leg for leg in legs if leg['job_id'] in job_ids]
    expected_phases = ['reposition', 'pick', 'place', 'pick', 'place']
    if ([leg['phase'] for leg in job_routes] != expected_phases
            or any(leg['state'] != 'finished' for leg in job_routes)):
        raise RuntimeError('continuous shipment route journal differs')
    expected_observations = ['N01', 'N06']
    observations = [event['payload']['shelf'] for event in inbox if event['kind'] == 'task'
                    and event['payload']['action'] == 'observe' and event['payload']['result'] == 'done']
    observation_routes = [leg['order']['action_at_end']['shelf'] for leg in legs
                          if leg['phase'] == 'observe' and leg['state'] == 'finished']
    if observations[:2] != expected_observations or observation_routes[:2] != expected_observations:
        raise RuntimeError('both unfixed shelves were not observed by the robot')
    results = {event['event_id']: event['payload'] for event in inbox if event['kind'] == 'task'}
    if any(action['event_id'] not in results or results[action['event_id']]['order_id'] != action['order_id']
           or results[action['event_id']]['result'] != 'done' for action in actions):
        raise RuntimeError('Twin actions do not match durable MQTT task evidence')
    return dict(jobs=jobs, actions=actions, route_history=legs, camera_slot=slots[4],
                camera_frame_counts=camera.counts, claim_count=0, world=world,
                task_and_rear_clear=[event for event in inbox if event['kind'] in ('task', 'event')],
                native_twin_probes=probe.completed, next_observation_route=final['routes'])


def _monitor(out, socket, camera, url, services, timeout):
    messages = []
    final = None
    prior = None
    completed_at = None
    probe = ContinuousTwinProbe()
    deadline = time.monotonic() + timeout
    next_capture, next_status = 0, 0
    with (out / 'timeline.jsonl').open('w', encoding='utf-8') as timeline, \
            (out / 'twin.jsonl').open('w', encoding='utf-8') as wire:
        try:
            while time.monotonic() < deadline:
                for name, process in services.items():
                    if process.poll() is not None:
                        raise RuntimeError(f'{name} exited before the continuous scenario completed')
                now = time.monotonic()
                if now >= next_capture:
                    camera.capture()
                    next_capture = now + .5
                if now >= next_status:
                    final = _get(url + '/live/status')
                    summary = _summary_state(final)
                    slot = final['inventory']['slots'][4]
                    summary['camera_slot'] = {key: slot[key] for key in ('state', 'product_type', 'fresh', 'observer')}
                    if summary != prior:
                        timeline.write(json.dumps(summary) + '\n')
                        timeline.flush()
                        if prior is None or summary['jobs'] != prior['jobs'] or summary['routes'] != prior['routes']:
                            print('작업:', summary['jobs'], '경로:', summary['routes'], flush=True)
                        prior = summary
                    jobs = final['inventory']['jobs']
                    if any(job['state'] == 'unknown' for job in jobs) or any(leg['state'] == 'blocked' for leg in final['routes']):
                        raise RuntimeError('continuous physical scheduler blocked a route or inventory job')
                    if [job['state'] for job in jobs] == ['completed', 'completed']:
                        completed_at = now if completed_at is None else completed_at
                        if not final['inventory']['claims'] and probe.complete:
                            return _verify(out, final, messages, camera, jobs, probe)
                        if now - completed_at > 5:
                            raise RuntimeError('completed jobs lack confirmed Twin actions or claim release')
                    next_status = now + .25
                try:
                    raw = socket.recv(timeout=.05)
                    message = json.loads(raw)
                    probe.accept(raw, message)
                    messages.append(message)
                    wire.write(json.dumps(message) + '\n')
                    wire.flush()
                except TimeoutError:
                    pass
            raise TimeoutError('continuous scheduler did not complete both jobs')
        finally:
            if final is not None:
                _write(out / 'final-status.json', final)


def run(out, *, broker_deps=None, timeout=240, speed=3.0, start_delay=0, web_port=None, unreal_auth=False,
        mosquitto=None, openssl=None, broker_host='127.0.0.1', launch_twin=None, wait_for_twin=False):
    if not 30 <= timeout <= 600 or not math.isfinite(speed) or not 0 < speed <= 10 or not 0 <= start_delay <= 120:
        raise ValueError('invalid continuous demo timing')
    if web_port is not None and not 1 <= web_port <= 65535:
        raise ValueError('invalid web port')
    address = ipaddress.IPv4Address(broker_host)
    if broker_host != '127.0.0.1' and (not mosquitto or not any(address in network for network in PRIVATE_NETWORKS)):
        raise ValueError('LAN test MQTT requires a local private IP and test-owned TLS Mosquitto')
    if not mosquitto:
        broker_deps = Path(broker_deps or ROOT / '.venv/broker-deps').resolve()
        if not (broker_deps / 'amqtt').is_dir():
            raise ValueError('isolated aMQTT dependencies required')
    token = os.getenv('AGV_TWIN_UNREAL_TOKEN', '') if unreal_auth else ''
    if unreal_auth and not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', token):
        raise ValueError('set a new AGV_TWIN_UNREAL_TOKEN for the isolated Unreal test')
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    broker_port, web_port = _port(broker_host), web_port or _port()
    while broker_port == web_port:
        broker_port = _port(broker_host)
    url = f'http://127.0.0.1:{web_port}'
    config, inventory = out / 'live.json', out / 'robot-inventory.json'
    _write(config, {'map_file': str(ROOT / 'maps/mat_ssafy_v3.json'),
                    'route_database': 'routes.sqlite3', 'inventory_database': 'inventory.sqlite3',
                    'robots': {ROBOT_ID: {'start_node': START_NODE, 'incoming_edge': INCOMING_EDGE,
                                          'twin_id': 'AGV_01', 'parking_node': 'D07'}},
                    'cameras': {'N02': 'demo-n02'}, 'dispatch_enabled': True, 'auto_observe': True,
                    # Rendering full camera frames on the virtual robot can
                    # stall its telemetry while Unreal is sharing the CPU.
                    'state_max_age': 10 if (launch_twin or wait_for_twin) else 3,
                    'inventory_max_age': 5, 'leg_timeout': 180})
    _write(inventory, {'N01': {'1': 'milk'}, 'N02': {}, 'N06': {}})
    env = isolated_environment({key: value for key, value in os.environ.items()
                                if not key.lower().startswith('agv_')})
    site = sysconfig.get_paths()['purelib']
    env.update({'PYTHONPATH': os.pathsep.join((str(ROOT), site)), 'PYTHONUTF8': '1',
                'PYTHONUNBUFFERED': '1', 'MQTT_HOST': broker_host, 'MQTT_PORT': str(broker_port),
                'AGV_LIVE_CONFIG': str(config), 'AGV_LIVE_DEMO': '1', 'PYTHON_DOTENV_DISABLED': '1',
                'AGV_N02_CAMERA': '1', 'AGV_MAP_TRACKING': '1', 'AGV_JETSON_01': ROBOT_ID})
    broker_env = dict(env, PYTHONPATH=os.pathsep.join((str(broker_deps), site))) if not mosquitto else None
    server_env = dict(env, AGV_TWIN_UNREAL_TOKEN=token) if unreal_auth else env
    origin = 'http://127.0.0.1' if unreal_auth else None
    headers = {'X-AGV-Twin-Token': token} if unreal_auth else None
    started = time.monotonic()
    summary = dict(passed=False, mode='continuous-virtual-n02-camera', server=url,
                   broker=f'{broker_host}:{broker_port}', broker_type='mosquitto' if mosquitto else 'amqtt',
                   mqtt_tls=bool(mosquitto), native_origin_auth=unreal_auth,
                   started_at=datetime.now(timezone.utc).isoformat())
    _write(out / 'run.json', summary)
    try:
        with ExitStack() as stack:
            if mosquitto:
                broker, credentials = start_mosquitto(stack, out, executable=mosquitto, openssl=openssl,
                                                       host=broker_host, port=broker_port, robot=ROBOT_ID,
                                                       shelves={'N02': 'demo-n02'})
                server_args = ['-m', 'server.tools.direct_control', '--web-port', str(web_port)]
                server_env = {**server_env, **credentials['controller']}
                robot_env = {**env, **credentials['robot']}
                camera_connection = isolated_mqtt_settings(broker_host, tls=True, env=credentials['camera'])
                robot_broker_args = ['--broker-host', broker_host, '--broker-tls']
            else:
                broker = _start(stack, ['-c', BROKER_SCRIPT, str(broker_port)], broker_env, out / 'broker.log')
                wait_for_ready_log(broker, out / 'broker.log', '[AGV_ISOLATED_BROKER_READY]:' + str(broker.pid), 'broker', 30)
                server_args = ['-m', 'uvicorn', 'server.main:app', '--host', '127.0.0.1',
                               '--port', str(web_port), '--workers', '1', '--no-proxy-headers']
                robot_env = env
                camera_connection = isolated_mqtt_settings(broker_host, env={})
                robot_broker_args = []
            server = _start(stack, server_args, server_env, out / 'server.log')
            wait_for_ready_log(server, out / 'server.log', 'INFO:     Started server process [{}]'.format(server.pid), 'server', 30)
            wait_for_ready_log(server, out / 'server.log', f'INFO:     Uvicorn running on {url} (Press CTRL+C to quit)', 'server', 30)
            services = {'broker': broker, 'server': server}
            _wait(lambda: _get(url + '/live/status')['mqtt']['ready'], services, 30, 'live MQTT')
            # The internal test socket is opened later. A slow editor or shader
            # build cannot consume the first grab before a viewer has joined.
            if launch_twin or wait_for_twin:
                print('트윈 접속 대기 ·', url + '/control/', flush=True)
                if launch_twin:
                    services['Unreal'] = launch_twin()
                _wait(lambda: _get(url + '/control/status')['peers'] > 0, services, 900, 'external twin')
                summary['external_twin_connected'] = True
                print('외부 트윈 연결 확인 · 가상 장비를 시작합니다.', flush=True)
            robot = _start(stack, ['-m', 'sim.live_replenishment_robot', '--port', str(broker_port),
                                   '--robot-id', ROBOT_ID, '--start', START_NODE, '--incoming-edge', INCOMING_EDGE,
                                   '--inventory', str(inventory), '--out', str(out / 'robot'),
                                   '--max-time', str(timeout + start_delay + 90), '--speed', str(speed),
                                   '--stop-file', str(out / 'robot.stop'), *robot_broker_args],
                           robot_env, out / 'robot.log')
            services['robot'] = robot
            _wait(lambda: bool(_get(url + '/live/status')['robots'].get(ROBOT_ID)), services, 45, 'virtual JETANK state')
            print('중앙 관제 서버 준비됨:', url + '/control/', flush=True)
            if start_delay:
                observation_start = time.monotonic() + start_delay
                _wait(lambda: time.monotonic() >= observation_start, services, start_delay + 2, 'start of camera')
            socket = stack.enter_context(connect(f'ws://127.0.0.1:{web_port}/ws/digital-twin',
                                                 proxy=None, origin=origin, additional_headers=headers,
                                                 open_timeout=3, close_timeout=1))
            camera = ContinuousCamera(stack, broker_port, out, camera_connection)
            summary.update(_monitor(out, socket, camera, url, services, timeout))
            # The live runtime can already have started the next observation.
            # Both intended jobs are terminal before stopping the virtual peer.
            (out / 'robot.stop').write_text('continuous test complete\n', encoding='ascii')
            if robot.wait(timeout=15) != 0:
                raise RuntimeError('virtual robot did not finish cleanly')
            robot_result = json.loads((out / 'robot/result.json').read_text(encoding='utf-8'))
            if robot_result['finish_reason'] != 'peer_finished':
                raise RuntimeError('virtual robot did not finish on the test stop condition')
            logs = _get(url + '/logs?limit=1000')
            _write(out / 'operation-logs.json', logs)
            actions = [(r['agv_id'], r['event_type'], r['shelf_id']) for r in logs['logs']
                       if r['event_type'] in ('PICK_SUCCESS', 'PLACE_SUCCESS')]
            expected = [('AGV_01', 'PICK_SUCCESS' if verb == 'grab' else 'PLACE_SUCCESS', shelf)
                        for verb, shelf, _ in EXPECTED_ACTIONS]
            if actions != expected or any(r['source'] != 'simulation' for r in logs['logs']):
                raise RuntimeError('operation log and confirmed twin actions differ')
            summary['log_actions'] = actions
            summary.update(passed=True, virtual_robot_result=robot_result)
            print('입고→우유 매대→고객 매대 연속 검증 성공', flush=True)
            if launch_twin:
                print('작업 기록 조회 중 · Unreal 창을 닫으면 시연 서버가 종료됩니다.', flush=True)
                _write(out / 'run.json', summary)
                services['Unreal'].wait()
    except (Exception, KeyboardInterrupt) as error:
        summary['error'] = str(error) or type(error).__name__
        raise
    finally:
        summary.update(elapsed_seconds=round(time.monotonic() - started, 2),
                       finished_at=datetime.now(timezone.utc).isoformat())
        _write(out / 'run.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--broker-deps', type=Path, default=ROOT / '.venv/broker-deps')
    parser.add_argument('--mosquitto-exe', type=Path, help='test-owned TLS/ACL Mosquitto executable')
    parser.add_argument('--openssl-exe', type=Path, help='OpenSSL used to generate a temporary test certificate')
    parser.add_argument('--broker-host', default='127.0.0.1', help='literal local interface address for the test broker')
    parser.add_argument('--timeout', type=int, default=240)
    parser.add_argument('--speed', type=float, default=3.0)
    parser.add_argument('--start-delay', type=int, default=0)
    parser.add_argument('--web-port', type=int)
    parser.add_argument('--unreal-auth', action='store_true')
    parser.add_argument('--wait-for-twin', action='store_true', help='start only after an external viewer connects')
    args = parser.parse_args()
    out = args.out or ROOT / 'data' / ('live-continuous-' + time.strftime('%Y%m%d-%H%M%S'))
    print('검증 로그:', out.resolve(), flush=True)
    run(out, broker_deps=args.broker_deps, timeout=args.timeout, speed=args.speed,
        start_delay=args.start_delay, web_port=args.web_port, unreal_auth=args.unreal_auth,
        mosquitto=args.mosquitto_exe, openssl=args.openssl_exe, broker_host=args.broker_host,
        wait_for_twin=args.wait_for_twin)


if __name__ == '__main__':
    main()
