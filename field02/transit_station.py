"""Supervise physical-2 with an optional single-session browser controller."""
import argparse
from contextlib import contextmanager, ExitStack
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import webbrowser

import uvicorn

from server.integrated_station import _check_session
from server.tools import field_session as field, pi_control, session_ssh


def check_observer():
    """Require the existing passive Pi dashboard. Do not follow redirects or use a proxy."""
    conn = HTTPConnection(pi_control.HOST, pi_control.WEB, timeout=3)
    try:
        conn.request('GET', '/control/status')
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError('Pi 관제 상태를 확인할 수 없습니다.')
        status = json.loads(response.read(1024 * 1024))
    finally:
        conn.close()
    live = status.get('live') if isinstance(status, dict) else None
    if (not isinstance(live, dict) or 'field_phase' in status or status.get('connected') is not True
            or status.get('ready') is not True or live.get('source') != 'live'
            or live.get('dispatch_enabled') is not False or live.get('robots') != {}
            or live.get('map_id') != 'mat_ssafy_v3@v0' or not isinstance(live.get('mqtt'), dict)
            or live['mqtt'].get('connected') is not True or live['mqtt'].get('ready') is not True):
        raise RuntimeError('관측 전용 관제와 Pi MQTT 연결 상태를 확인하세요.')


def station_environment(folder, token):
    settings = session_ssh.load_settings(slot='02')
    session_ssh.check_vehicle(settings, '02')
    transit = field.transit_environment(folder, slot='02')
    cfg = json.loads((folder / 'session.json').read_bytes())
    _check_session(folder, cfg, '02')
    if (not re.fullmatch('[0-9a-f]{16}', cfg.get('session', ''))
            or any((folder / name).exists() for name in ('route.jsonl', 'progress.jsonl', 'station-02'))):
        raise ValueError('사용하지 않은 새 TeamServe 02 세션이 필요합니다.')
    if cfg['port'] in (pi_control.TUNNEL, pi_control.WEB):
        raise ValueError('주행 브로커와 기존 관제 포트가 겹칩니다.')
    if (folder / 'receiver.key').exists():
        raise ValueError('실물 세션에는 2번 Jetson에서 만든 CSR이 필요합니다.')
    for name in ('ca.crt', 'broker.crt', 'broker.key', 'server.crt', 'server.key', 'receiver.crt'):
        path = folder / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError('새 TeamServe 세션의 인증서와 키를 확인하세요.')

    # Preserve the observer configuration, but never share its SQLite leases,
    # inventory, credentials or route history. Keep the new journals for audit.
    env = field.server_env(os.environ, token, config=field.CONFIG, robot='physical-2', slot='02')
    env.update(transit)
    for name in tuple(env):
        if name.upper().startswith('SSH_') or name.upper() in ('AGV_SESSION_SSH', 'SSLKEYLOGFILE'):
            del env[name]
    spec = json.loads(field.CONFIG.read_bytes())
    team_map = (field.ROOT / 'maps/mat_ssafy_v3.json').resolve(strict=True)
    drive_map = field.ROOT / 'server/examples/mat_ssafy_v3.json'
    if ((field.CONFIG.parent / spec['map_file']).resolve(strict=True) != team_map
            or json.loads(team_map.read_bytes()) != json.loads(drive_map.read_bytes())):
        raise ValueError('2번 관제와 주행 지도가 일치하지 않습니다.')
    spec.update(map_file=str(team_map), route_database='routes.sqlite3', inventory_database='inventory.sqlite3')
    journal = folder / 'station-02'
    journal.mkdir()
    config = journal / 'live.json'
    config.write_text(json.dumps(spec), encoding='utf-8')
    env['AGV_LIVE_CONFIG'] = str(config)
    return env


@contextmanager
def isolated(env):
    previous = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(env)
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


class StationServer(uvicorn.Server):
    """Use the existing app lifespan, including its broker and supervisor shutdown."""
    def __init__(self, resources, viewer, bridge=None):
        super().__init__(uvicorn.Config('server.main:app', host=pi_control.HOST, port=field.WEB,
                                        workers=1, proxy_headers=False, access_log=False,
                                        log_level='warning', lifespan='on'))
        self.resources = resources
        self.viewer = viewer
        self.bridge = bridge

    def open_console(self, app):
        from server.field_console import FieldConsole
        if app.state.field_station is None or not self.viewer:
            raise RuntimeError('2호기 주행 서버와 Unreal 설정을 확인하세요.')

        def watching():
            mqtt = app.state.mqtt_service.snapshot()
            return (bool(getattr(app.state, 'twin_peers', ()))
                    and mqtt['connected'] is True and mqtt['ready'] is True)

        secret = secrets.token_urlsafe(32)
        app.state.field_console = FieldConsole(secret, self.bridge, viewer_ready=watching)
        self.resources.callback(setattr, app.state, 'field_console', None)
        self.resources.callback(self.bridge.close)
        self.bridge.bind_log(app.state.live_runtime.operation_logs)
        self.bridge.start(app.state.field_station)
        # The fragment is removed by control.html. Never print the link or persist the token.
        try:
            opened = webbrowser.open(f'http://127.0.0.1:{field.WEB}/control/#field-session={secret}')
        except (OSError, webbrowser.Error):
            opened = False
        if not opened:
            print('관제 화면을 열지 못했습니다. 정차를 확인하고 Ctrl+C 후 기본 브라우저 설정을 확인하세요.')

    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if not self.started:
            return
        print('physical-2 감독 관제 http://127.0.0.1:8790/control/ · 정차와 수신기 종료 후 Ctrl+C', flush=True)
        if self.viewer:
            try:
                process = field.viewer(field.WEB, os.environ['AGV_TWIN_UNREAL_TOKEN'], True)
            except OSError:
                print('8790 Unreal 실행 실패 · 웹 관제는 유지됩니다.', file=sys.stderr)
            else:
                self.resources.callback(pi_control.stop, process)
        if self.bridge is not None:
            from server.main import app
            self.open_console(app)


def run(folder, *, viewer=False, bridge=None):
    # Bind exclusively before consuming a session. Neither 8788 nor 11883 is ours.
    with socket.socket() as web, ExitStack() as resources:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            web.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        web.bind((pi_control.HOST, field.WEB))
        check_observer()
        env = station_environment(folder.resolve(strict=True), secrets.token_urlsafe(32))
        with isolated(env):
            StationServer(resources, viewer, bridge).run(sockets=[web])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--transit-folder', type=Path, required=True, help='새 TeamServe 02 세션')
    parser.add_argument('--viewer', action=argparse.BooleanOptionalAction, default=False,
                        help='8790용 별도 Unreal 창 열기 (기본 꺼짐)')
    args = parser.parse_args(argv)
    try:
        run(args.transit_folder, viewer=args.viewer)
    except KeyboardInterrupt:
        print('2번 주행 관제를 종료했습니다. 기존 03·05 창은 유지합니다.')
    except (ValueError, OSError, RuntimeError, HTTPException, KeyError, TypeError) as error:
        print('2번 관제 시작 실패 ·', error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
