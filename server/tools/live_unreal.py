"""Launch the native live Unreal client with the same local observation settings."""
import argparse
import os
from pathlib import Path
import secrets
import subprocess

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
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


def _default_project():
    bundled = ROOT / 'AGV-Twin/agvSimulation.uproject'
    sibling = ROOT.parent / 'AGV-Twin/agvSimulation.uproject'
    if bundled.is_file() or not sibling.is_file():
        return bundled
    return sibling


def _validate_paths(editor, project):
    editor, project = Path(editor).resolve(), Path(project).resolve()
    if not editor.is_file():
        raise ValueError('Unreal Editor 실행 파일을 찾을 수 없습니다.')
    if not project.is_file() or project.suffix.lower() != '.uproject':
        raise ValueError('기존 .uproject 파일을 지정해야 합니다.')
    level = project.parent / 'Content/AGV/NewMap.umap'
    if not level.is_file() or level.stat().st_size < 256:
        raise ValueError('NewMap을 찾을 수 없습니다. 트윈 폴더에서 git lfs pull을 확인하세요.')
    return editor, project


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


def run_session(args, editor, project, settings):
    env = editor_environment(os.environ, settings, args.web_port)
    if args.mode == 'pi' or (args.mode == 'connect' and args.show_observations):
        env['AGV_TWIN_SHOW_OBSERVATIONS'] = '1'
    if args.mode == 'connect':
        launch(editor, project, env, play=args.play)
        return
    def start():
        return launch(editor, project, env, play=True)

    from server.tools import pi_control
    if args.web_port != pi_control.WEB:
        raise ValueError('Pi SSH 실행은 8788 포트를 사용합니다.')
    # Always monitor the two towers, even if another shell selected a dispatch configuration.
    os.environ['AGV_LIVE_CONFIG'] = 'server/examples/live_two_towers.json'
    os.environ['AGV_TWIN_UNREAL_TOKEN'] = env['AGV_TWIN_UNREAL_TOKEN'] = secrets.token_urlsafe(32)
    if 'AGV_OBSERVATION_API_TOKEN' in env:
        os.environ['AGV_OBSERVATION_API_TOKEN'] = env['AGV_OBSERVATION_API_TOKEN']
    pi_control.run(live=True, on_ready=start)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--editor', type=Path)
    parser.add_argument('--project', type=Path, default=_default_project())
    parser.add_argument('--mode', choices=('connect', 'pi'), default='connect')
    parser.add_argument('--play', action='store_true', help='open NewMap directly in game mode when connecting')
    parser.add_argument('--show-observations', action='store_true',
                        help='show the local control status overlay in connect mode')
    parser.add_argument('--settings', type=Path, help='controller settings containing any local observation tokens')
    parser.add_argument('--web-port', type=int, default=8788)
    args = parser.parse_args(argv)
    try:
        editor, project = _validate_paths(args.editor or _default_editor(), args.project)
        settings = dotenv_values(args.settings.resolve(strict=True), interpolate=False) if args.settings else {}
        run_session(args, editor, project, settings)
    except KeyboardInterrupt:
        print('관제 실행을 종료했습니다.')
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
