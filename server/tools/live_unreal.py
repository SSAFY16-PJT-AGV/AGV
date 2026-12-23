"""Launch the native live Unreal client with the same local observation settings."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import secrets
import subprocess
import sysconfig
import time

from dotenv import dotenv_values

from server.tools.twin_multi_test import ROOT, isolated_environment, validate_paths, wait_for_ready_log


DEFAULT_UE_ROOT = Path(r'C:\Program Files\Epic Games\UE_5.7')


def _default_editor():
    binary = 'Engine/Binaries/Win64/UnrealEditor.exe'
    if os.getenv('AGV_UE_ROOT'):
        return Path(os.environ['AGV_UE_ROOT']) / binary
    editor = DEFAULT_UE_ROOT / binary
    profile = os.getenv('USERPROFILE')
    if profile and not editor.is_file():
        editor = Path(profile) / 'Epic Games/UE_5.7' / binary
    return editor


def editor_environment(source, settings, web_port):
    if type(web_port) is not int or not 1 <= web_port <= 65535:
        raise ValueError('invalid local control port')
    env = {key: value for key, value in source.items()
           if not key.upper().startswith(('AGV_', 'MQTT_')) and not key.lower().endswith('_proxy')}
    env['AGV_TWIN_URL'] = f'ws://127.0.0.1:{web_port}/ws/digital-twin'
    env['AGV_TWIN_LIVE_INVENTORY'] = '1'
    env['NO_PROXY'] = '127.0.0.1,localhost'
    for name in ('AGV_TWIN_UNREAL_TOKEN', 'AGV_OBSERVATION_API_TOKEN'):
        value = settings.get(name, source.get(name))
        if value is not None:
            env[name] = value
    return env


def launch(editor, project, env, *, play):
    args = [str(editor), str(project)]
    if play:
        args.extend(['/Game/AGV/NewMap', '-game', '-windowed', '-ResX=1280', '-ResY=720'])
    process = subprocess.Popen([*args, '-NoSplash'], cwd=project.parent, env=env)
    print('Unreal · {} (PID {})'.format(env['AGV_TWIN_URL'], process.pid), flush=True)
    return process


def run_logistics(folder, port, launch_twin):
    """Run the team's unchanged dual-robot test in its own process, never on the Pi broker."""
    from server.tools.live_pipeline_demo import _get, _start
    script = folder / 'test_ws_server_inventory_logistics.py'
    if not script.is_file() or not (folder / 'warehouse_map.json').is_file():
        raise ValueError('AGV-Logistics 폴더에 feature/server-logistics-and-logging을 준비하세요.')
    url = f'http://127.0.0.1:{port}'
    out = ROOT / 'data' / ('logistics-' + time.strftime('%Y%m%d-%H%M%S'))
    out.mkdir(parents=True, exist_ok=False)
    env = isolated_environment({k: v for k, v in os.environ.items() if not k.upper().startswith('AGV_')})
    env.update(PYTHONPATH=sysconfig.get_path('purelib'), PYTHONUTF8='1')
    with ExitStack() as stack:
        log = out / 'server.log'
        server = _start(stack, ['-B', str(script), '--port', str(port)], env, log)
        wait_for_ready_log(server, log, f'INFO:     Uvicorn running on {url} (Press CTRL+C to quit)', 'logistics')
        # This test server allows one WebSocket only. An HTTP check cannot consume its scenario.
        if _get(url + '/').get('mode') != 'inventory_logistics_test_only':
            raise RuntimeError('unexpected logistics server')
        print('팀 물류 시연 · 가상 AGV 2대 ·', url + '/logs', flush=True)
        viewer = launch_twin()
        while viewer.poll() is None:
            if server.poll() is not None:
                raise RuntimeError(f'물류 서버 종료 · {log}')
            time.sleep(.5)


def run_session(args, editor, project, settings):
    env = editor_environment(os.environ, settings, args.web_port)
    if args.mode == 'pi' or (args.mode == 'connect' and args.show_observations):
        env['AGV_TWIN_SHOW_OBSERVATIONS'] = '1'
    if args.mode == 'connect':
        launch(editor, project, env, play=args.play)
        return
    level = project.parent / 'Content/AGV/NewMap.umap'
    if not level.is_file() or level.stat().st_size < 256:
        raise ValueError('NewMap을 찾을 수 없습니다. 트윈 폴더에서 git lfs pull을 확인하세요.')

    def start():
        return launch(editor, project, env, play=True)

    if args.mode == 'pi':
        from server.tools import pi_control
        if args.web_port != pi_control.WEB:
            raise ValueError('Pi SSH 실행은 8788 포트를 사용합니다.')
        # Always monitor the two towers, even if another shell selected a dispatch configuration.
        os.environ['AGV_LIVE_CONFIG'] = pi_control.OBSERVER_CONFIG
        os.environ['AGV_TWIN_UNREAL_TOKEN'] = env['AGV_TWIN_UNREAL_TOKEN'] = secrets.token_urlsafe(32)
        if 'AGV_OBSERVATION_API_TOKEN' in env:
            os.environ['AGV_OBSERVATION_API_TOKEN'] = env['AGV_OBSERVATION_API_TOKEN']
        pi_control.run(live=True, on_ready=start, risk_slot=args.risk_slot)
        return

    # Do not forward operational tokens to any simulation process.
    env.pop('AGV_OBSERVATION_API_TOKEN', None)
    env.pop('AGV_TWIN_UNREAL_TOKEN', None)
    if args.mode == 'logistics':
        run_logistics(ROOT.parent / 'AGV-Logistics', args.web_port, start)
        return
    from server.tools import live_continuous_demo
    os.environ['AGV_TWIN_UNREAL_TOKEN'] = env['AGV_TWIN_UNREAL_TOKEN'] = secrets.token_urlsafe(32)
    out = ROOT / 'data' / ('live-continuous-' + time.strftime('%Y%m%d-%H%M%S'))
    print('격리 MQTT · 가상 카메라와 JETANK ·', out, flush=True)
    live_continuous_demo.run(out, web_port=args.web_port, unreal_auth=True, launch_twin=start, timeout=480)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--editor', type=Path)
    parser.add_argument('--project', type=Path, default=ROOT / 'AGV-Twin/agvSimulation.uproject')
    parser.add_argument('--mode', choices=('connect', 'demo', 'logistics', 'pi'), default='connect')
    parser.add_argument('--play', action='store_true', help='open NewMap directly in game mode when connecting')
    parser.add_argument('--show-observations', action='store_true',
                        help='show the local control status overlay in connect mode')
    parser.add_argument('--settings', type=Path, help='controller settings containing any local observation tokens')
    parser.add_argument('--web-port', type=int, default=8788)
    parser.add_argument('--risk-slot', choices=('01', '02'), help='observe one physical ultrasonic sensor in Pi mode')
    args = parser.parse_args(argv)
    if args.risk_slot is not None and args.mode != 'pi':
        parser.error('--risk-slot requires --mode pi')
    try:
        editor, project, _ = validate_paths(args.editor or _default_editor(), args.project, None)
        settings = dotenv_values(args.settings.resolve(strict=True), interpolate=False) if args.settings else {}
        run_session(args, editor, project, settings)
    except KeyboardInterrupt:
        print('관제 실행을 종료했습니다.')
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
