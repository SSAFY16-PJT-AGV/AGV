"""Prepare and run the Pi-free MQTT broker for configured real field devices."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess

from server.tools.direct_control import DEFAULT_CONFIG, ROOT
from server.tools.mosquitto_setup import (camera_topics, controller_topics, mqtt_env,
                                         prepare_broker_files, robot_topics)


def field_permissions(config):
    robots, cameras = config['robots'], config['cameras']
    if (not isinstance(robots, dict) or len(robots) > 2
            or any(not re.fullmatch(r'physical-[A-Za-z0-9_.-]{1,52}', robot) for robot in robots)):
        raise ValueError('field broker requires configured physical robot IDs')
    if not robots and (config.get('dispatch_enabled') is not False or config.get('auto_observe') is not False):
        raise ValueError('camera-only broker requires dispatch and auto-observe disabled')
    if (not isinstance(cameras, dict) or not cameras
            or any(not re.fullmatch(r'N0[1-6]', shelf) or not isinstance(camera, str) or not camera
                   for shelf, camera in cameras.items())):
        raise ValueError('field broker requires calibrated camera shelf bindings')
    roles = {'controller': controller_topics(robots, cameras)}
    robot_roles, camera_roles = {}, {}
    for number, robot in enumerate(robots, 1):
        role = 'robot-%d' % number
        roles[role] = robot_topics(robot)
        robot_roles[robot] = role
    for number, camera in enumerate(dict.fromkeys(cameras.values()), 1):
        role = 'camera-%d' % number
        shelves = [shelf for shelf, camera_id in cameras.items() if camera_id == camera]
        roles[role] = camera_topics(shelves)
        camera_roles[camera] = {'role': role, 'shelves': shelves}
    return roles, robot_roles, camera_roles


def _write_settings(path, values):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as output:
        output.write(''.join(key + '=' + json.dumps(str(value), ensure_ascii=False) + '\n'
                             for key, value in values.items()))


def prepare(out, *, executable, openssl, host, port, live_config, days=7):
    address = ipaddress.IPv4Address(host)
    private = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
    if address != ipaddress.IPv4Address('127.0.0.1') and not any(address in n for n in private):
        raise ValueError('bind the field broker to an explicit private interface IP')
    if type(port) is not int or not 1024 <= port <= 65535 or type(days) is not int or not 1 <= days <= 30:
        raise ValueError('invalid broker port or certificate lifetime')
    with socket.socket() as probe:
        probe.bind((host, port))
    live_config = Path(live_config).resolve(strict=True)
    permissions, robots, cameras = field_permissions(json.loads(live_config.read_text(encoding='utf-8-sig')))
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    config, cert, passwords = prepare_broker_files(
        out, executable=executable, openssl=openssl, host=host, port=port, permissions=permissions,
        days=days, log_path=out / 'broker.log')
    for role, password in passwords.items():
        # A Jetson receives its own env file and a copy of the public certificate.
        ca = cert.name if role.startswith('robot-') else cert.as_posix()
        values = mqtt_env(host, port, role, password, ca)
        if role == 'controller':
            values['AGV_LIVE_CONFIG'] = live_config.as_posix()
            values['AGV_TWIN_UNREAL_TOKEN'] = secrets.token_urlsafe(32)
        _write_settings(out / ('.env.' + role), values)
    manifest = {'host': host, 'port': port, 'config': config.name, 'certificate': cert.name,
                'controller': '.env.controller',
                'robots': {robot: '.env.' + role for robot, role in robots.items()},
                'cameras': {camera: {'settings': '.env.' + entry['role'], 'shelves': entry['shelves']}
                            for camera, entry in cameras.items()}}
    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return config, manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True, help='local PC IPv4 address reachable by the field devices')
    parser.add_argument('--port', type=int, default=8883)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG, help='existing physical live config')
    parser.add_argument('--out', type=Path, default=ROOT / 'data/field-broker')
    parser.add_argument('--mosquitto-exe', default=os.getenv('MOSQUITTO_EXE') or shutil.which('mosquitto'))
    parser.add_argument('--openssl-exe', default=os.getenv('OPENSSL_EXE'))
    parser.add_argument('--days', type=int, default=7)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args(argv)
    if not args.mosquitto_exe:
        parser.error('specify --mosquitto-exe or MOSQUITTO_EXE')
    try:
        executable = Path(args.mosquitto_exe).resolve(strict=True)
        config, manifest = prepare(args.out, executable=executable, openssl=args.openssl_exe,
                                   host=args.host, port=args.port, live_config=args.config, days=args.days)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    print('MQTT TLS 브로커 · {}:{}'.format(manifest['host'], manifest['port']))
    print('장비별 접속 설정 ·', config.parent / 'manifest.json', flush=True)
    if args.prepare_only:
        return 0
    try:
        return subprocess.call([str(executable), '-c', str(config)], cwd=executable.parent)
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
