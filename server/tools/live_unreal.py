"""Launch the native live Unreal client with the same local observation settings."""
import argparse
import os
from pathlib import Path
import subprocess

from dotenv import dotenv_values

from server.tools.twin_multi_test import validate_paths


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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--editor', type=Path, required=True)
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--settings', type=Path, help='controller settings containing any local observation tokens')
    parser.add_argument('--web-port', type=int, default=8788)
    args = parser.parse_args(argv)
    try:
        editor, project, _ = validate_paths(args.editor, args.project, None)
        settings = dotenv_values(args.settings.resolve(strict=True), interpolate=False) if args.settings else {}
        env = editor_environment(os.environ, settings, args.web_port)
        process = subprocess.Popen([str(editor), str(project), '-NoSplash'], cwd=project.parent, env=env)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print('Unreal · {} (PID {})'.format(env['AGV_TWIN_URL'], process.pid), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
