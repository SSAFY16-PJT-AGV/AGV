"""Launch a loopback-only web order demo with a temporary MQTT broker.

The optional Unreal project must already be built and contain the local
authentication patch. This tool never terminates an Unreal process.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError

from server.order_demo_engine import OrderDemoEngine
from server.tools.twin_multi_test import (BROKER_SCRIPT, HTTP, ROOT, SERVER_PORT,
    isolated_environment, server_environment, stop_process, validate_paths,
    wait_for_ready_log)


def clean_environment(source):
    # The shared helper strips MQTT, selected AGV settings and all proxies.
    # The standalone demo additionally excludes every other inherited AGV_ key.
    return isolated_environment({key: value for key, value in source.items()
                                 if not key.lower().startswith('agv_')})


def make_server_environment(source, port, token, map_path):
    env = server_environment(clean_environment(source), port, token)
    env['AGV_ORDER_DEMO_ENABLED'] = '1'
    env['AGV_ORDER_COORDINATED'] = '1'
    env['AGV_ORDER_FLEET'] = '1'
    env['AGV_ORDER_SHELF_SYNC'] = '1'
    env['AGV_ORDER_DEMO_MAP'] = str(Path(map_path).resolve())
    return env


def validate_inputs(map_path, editor, project, ddc, broker_deps):
    if bool(editor) != bool(project):
        raise ValueError('Unreal editor와 project는 함께 지정해야 합니다')
    if ddc and not editor:
        raise ValueError('DDC 경로는 Unreal editor와 함께 지정해야 합니다')
    if editor:
        editor, project, ddc = validate_paths(editor, project, ddc)
    else:
        editor = project = ddc = None
    path = Path(map_path).resolve()
    if not path.is_file():
        raise ValueError('Unreal 맵 JSON을 찾을 수 없습니다')
    raw = path.read_bytes()
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError('맵 파일이 너무 큽니다')
    try:
        OrderDemoEngine(json.loads(raw.decode('utf-8')))
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError('유효한 Unreal 맵 JSON이 아닙니다') from exc
    deps = Path(broker_deps).resolve()
    if not (deps / 'amqtt').is_dir():
        raise ValueError('aMQTT 의존성 폴더를 찾을 수 없습니다')
    return path, editor, project, ddc, deps


def _select_broker_port(http_port=SERVER_PORT):
    # Test the fixed Unreal listener port before launching any children.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('127.0.0.1', http_port))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    if port == http_port:
        raise RuntimeError('임시 브로커 포트가 충돌했습니다. 다시 실행하세요')
    return port


def wait_for_demo(server, log_path, timeout=20, *, http_port=SERVER_PORT):
    wait_for_ready_log(server, log_path,
                       'INFO:     Started server process [{}]'.format(server.pid), 'server', timeout)
    wait_for_ready_log(server, log_path,
                       f'INFO:     Uvicorn running on http://127.0.0.1:{http_port} (Press CTRL+C to quit)',
                       'server', timeout)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError('시연 서버가 준비되기 전에 종료됐습니다')
        try:
            with HTTP.open(f'http://127.0.0.1:{http_port}/order-demo/api/status', timeout=1) as response:
                if json.load(response).get('connected') is True and server.poll() is None:
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(0.1)
    raise TimeoutError('시연 서버가 MQTT에 연결되지 않았습니다')


def run(map_path, editor=None, project=None, ddc=None, broker_deps=ROOT / '.venv' / 'broker-deps',
        state_dir=ROOT / 'data' / 'order-demo-state', field_config=None, synthetic=False, team_shelves=False,
        auto_reroute_sim=False, http_port=SERVER_PORT):
    if type(http_port) is not int or not 1024 <= http_port <= 65535 or (not synthetic and http_port != SERVER_PORT):
        raise ValueError('Custom HTTP ports (1024-65535) require --synthetic')
    if type(auto_reroute_sim) is not bool or (auto_reroute_sim and field_config is None):
        raise ValueError('automatic virtual reroute requires an explicit field config')
    if team_shelves and (synthetic or editor is None or project is None or field_config is None):
        raise ValueError('team shelf mode requires Unreal and field config')
    if synthetic and (editor is not None or project is not None):
        raise ValueError('synthetic mode cannot be combined with Unreal')
    if synthetic and Path(state_dir).exists():
        raise ValueError('synthetic mode requires a new, nonexistent state directory')
    map_path, editor, project, ddc, broker_deps = validate_inputs(
        map_path, editor, project, ddc, broker_deps)
    if field_config is not None:
        if team_shelves:
            from server.team_shelf_web_mapping import load_team_shelf_mapping as load_field_twin_mapping
        else:
            from server.field_twin_mapping import load_field_twin_mapping
        field_config = Path(field_config).resolve()
        load_field_twin_mapping(field_config, json.loads(map_path.read_text(encoding='utf-8')))
    broker_port = _select_broker_port(http_port)
    token = secrets.token_urlsafe(32)
    broker_env = clean_environment(os.environ)
    broker_env['PYTHONPATH'] = str(broker_deps)
    server_env = make_server_environment(os.environ, broker_port, token, map_path)
    if field_config is not None:
        server_env['AGV_ORDER_FIELD_CONFIG'] = str(field_config)
    if team_shelves:
        server_env['AGV_ORDER_TEAM_SHELVES'] = '1'
    if auto_reroute_sim:
        server_env['AGV_ORDER_AUTO_REROUTE'] = '1'
    if state_dir is not None:
        server_env['AGV_ORDER_PERSIST_DIR'] = str(Path(state_dir).resolve())
    if synthetic:
        server_env['AGV_ORDER_ACTION_SOURCE'] = 'synthetic'
        server_env['AGV_SYNTHETIC_HTTP_PORT'] = str(http_port)
    editor_env = clean_environment(os.environ)
    editor_env['AGV_TWIN_UNREAL_TOKEN'] = token
    base_python = getattr(sys, '_base_executable', sys.executable)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    broker = server = None
    try:
        with tempfile.TemporaryDirectory(prefix='agv-order-demo-') as folder:
            broker_path, server_path = Path(folder) / 'broker.log', Path(folder) / 'server.log'
            with broker_path.open('w', encoding='utf-8') as broker_log, server_path.open('w', encoding='utf-8') as server_log:
                try:
                    broker = subprocess.Popen([base_python, '-c', BROKER_SCRIPT, str(broker_port)],
                                              cwd=ROOT, env=broker_env, stdout=broker_log,
                                              stderr=broker_log, creationflags=flags)
                    wait_for_ready_log(broker, broker_path,
                                       '[AGV_ISOLATED_BROKER_READY]:{}'.format(broker.pid), 'broker')
                    server = subprocess.Popen([base_python, '-m', 'uvicorn', 'server.order_demo_app:app',
                                               '--host', '127.0.0.1', '--port', str(http_port),
                                               '--workers', '1', '--no-proxy-headers'],
                                              cwd=ROOT, env=server_env, stdout=server_log,
                                              stderr=server_log, creationflags=flags)
                    wait_for_demo(server, server_path, http_port=http_port)
                    if editor:
                        cmd = [str(editor), str(project), '-NoSplash',
                               '-asynctexturecompilationmaxconcurrency=1']
                        if ddc is not None:
                            cmd.append('-LocalDataCachePath=' + str(ddc))
                        subprocess.Popen(cmd, env=editor_env)
                        print('Unreal에서 Content/AGV/NewMap을 열고 플레이하세요.', flush=True)
                    print(f'주문 화면: http://127.0.0.1:{http_port}/order-demo/', flush=True)
                    print(f'관제 화면: http://127.0.0.1:{http_port}/control/', flush=True)
                    print('Ctrl+C로 시연 서버와 브로커를 종료합니다. Unreal은 직접 닫으세요.', flush=True)
                    while True:
                        if server.poll() is not None:
                            if synthetic or auto_reroute_sim or (team_shelves and state_dir is None):
                                raise RuntimeError('가상 세계가 종료됐습니다. 이전 상태로 다시 시작할 수 없습니다')
                            print('시연 서버가 종료되어 저장된 상태로 재시작합니다.', flush=True)
                            server = subprocess.Popen([base_python, '-m', 'uvicorn', 'server.order_demo_app:app',
                                                       '--host', '127.0.0.1', '--port', str(SERVER_PORT),
                                                       '--workers', '1', '--no-proxy-headers'],
                                                      cwd=ROOT, env=server_env, stdout=server_log,
                                                      stderr=server_log, creationflags=flags)
                            wait_for_demo(server, server_path)
                        if broker is None or broker.poll() is not None:
                            # Keep the same server, simulated robots and DB alive.
                            # A failed broker restart is retried, never mistaken for
                            # permission to advance or to connect to a real broker.
                            print('격리 브로커가 종료되어 재시작을 시도합니다.', flush=True)
                            broker = None
                            try:
                                broker = subprocess.Popen([base_python, '-c', BROKER_SCRIPT, str(broker_port)],
                                                          cwd=ROOT, env=broker_env, stdout=broker_log,
                                                          stderr=broker_log, creationflags=flags)
                                wait_for_ready_log(broker, broker_path,
                                                   '[AGV_ISOLATED_BROKER_READY]:{}'.format(broker.pid), 'broker')
                            except (OSError, RuntimeError, TimeoutError):
                                if broker is not None:
                                    stop_process(broker)
                                broker = None
                                print('브로커 재시작 실패: 작업은 대기 상태로 유지됩니다.', flush=True)
                        time.sleep(0.2)
                finally:
                    try:
                        stop_process(server)
                    finally:
                        stop_process(broker)
    except KeyboardInterrupt:
        print('시연을 종료했습니다. Unreal은 직접 닫으세요.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--map', required=True, help='Unreal warehouse_map.json')
    parser.add_argument('--http-port', type=int, default=SERVER_PORT, help='local port for --synthetic')
    parser.add_argument('--editor', help='UnrealEditor executable')
    parser.add_argument('--project', help='patched and built .uproject')
    parser.add_argument('--ddc-path', help='optional existing Unreal derived data cache directory')
    parser.add_argument('--broker-deps', default=str(ROOT / '.venv' / 'broker-deps'),
                        help='directory containing separately installed aMQTT')
    parser.add_argument('--field-config', help='explicit isolated team-map/Unreal correspondence JSON')
    parser.add_argument('--state-dir', default=None,
                        help='persistent isolated simulation state directory')
    parser.add_argument('--synthetic', action='store_true',
                        help='use a fresh in-process simulated world instead of Unreal')
    parser.add_argument('--team-shelves', action='store_true',
                        help='use the six-shelf Unreal demo; use --state-dir for durable state')
    parser.add_argument('--auto-reroute-sim', action='store_true',
                        help='enable bounded automatic reroute for isolated simulated robots (requires --field-config)')
    args = parser.parse_args()
    try:
        if args.synthetic and not args.state_dir:
            raise ValueError('--synthetic requires an explicit new --state-dir')
        state_dir = args.state_dir if args.team_shelves else args.state_dir or ROOT / 'data' / (
            'field-order-demo-state' if args.field_config else 'order-demo-state')
        run(args.map, args.editor, args.project, args.ddc_path, args.broker_deps, state_dir,
            field_config=args.field_config, synthetic=args.synthetic, team_shelves=args.team_shelves,
            auto_reroute_sim=args.auto_reroute_sim, http_port=args.http_port)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        print('시연 실패: {}'.format(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
