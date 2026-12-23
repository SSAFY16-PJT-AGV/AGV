"""One locally attended drive and shelf dashboard on the Pi MQTT transport."""
from contextlib import ExitStack
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import webbrowser

import uvicorn
from dotenv import dotenv_values

from agv.nav import NavMap
from server.charge_trip import RAW
from server.tools import field_session as field, pi_control, session_ssh
from .transit_station import isolated


def vehicle(slot, previous, origin):
    if slot not in ('01', '02'):
        raise ValueError('차량 번호를 확인하세요.')
    graph=NavMap(RAW)
    if origin not in graph.by_color.values():
        raise ValueError('출발 패치는 N01~N08 중 하나입니다.')
    entries=[e for e in graph.edges_into(origin) if graph.edges[e]['from']==previous]
    if len(entries)!=1:
        raise ValueError('지도에서 출발 패치로 들어오는 바로 이전 지점을 확인하세요.')
    return dict(start_node=origin, incoming_edge=entries[0], twin_id='AGV_' + slot)


def fleet_profile(positions):
    robots = {}
    for slot, (previous, origin) in positions.items():
        spec = vehicle(slot, previous, origin)
        if any(r['start_node'] == origin for r in robots.values()):
            raise ValueError('두 차량의 출발 위치는 서로 달라야 합니다.')
        robots['physical-' + slot[-1]] = spec
    if not robots:
        raise ValueError('사용할 기체를 선택하지 않았습니다.')
    cfg=json.loads(field.CONFIG.read_bytes())
    cfg['cameras']['N01']='tower-input'
    cfg.update(map_file=str((field.ROOT/'maps/mat_ssafy_v3.json').resolve()),
               route_database='routes.sqlite3',inventory_database='inventory.sqlite3',
               dispatch_enabled=True,manual_transfer=True,auto_observe=False,
               robots=robots)
    return cfg


def profile(previous,origin):
    return fleet_profile({'02': (previous,origin)})


def select_vehicles(settings):
    pi_control.ssh_args(settings)
    print('한 기체에는 통합 MQTT 수신기 하나만 사용하세요. 전용 주행 시험이나 다른 제어 프로그램과 동시에 사용할 수 없습니다.')
    print('사용할 기체마다 직전 지점과 현재 패치를 입력하세요. 예시 N08 N06')
    print('트랙 밖에 있는 미사용 기체는 Enter로 건너뛰세요. 트랙 위 기체는 모두 등록하세요.')
    positions = {}
    for slot in ('01', '02'):
        if not settings.get('JETSON_' + slot + '_SSH_TARGET'):
            print(slot + '호기 미등록 · AGV.cmd 장비 등록 ' + ('6' if slot=='01' else '02S') + ' 이용')
            continue
        session_ssh.check_vehicle(settings, slot)
        fields = input(slot + '호기 직전 지점과 현재 패치 > ').upper().split()
        if not fields:
            continue
        if len(fields)!=2:
            raise ValueError('지점 두 개를 입력하세요. 예시 N08 N06')
        positions[slot] = fields
    return fleet_profile(positions)


class SessionViewer:
    """Own only the viewer launched by this session. Never restart a robot."""
    def __init__(self, token):
        self.token = token
        self.process = None
        self.lock = threading.Lock()
        self.closed = False

    def stopped(self):
        return not self.closed and (self.process is None or self.process.poll() is not None)

    def reopen(self):
        with self.lock:
            if not self.stopped():
                return False
            self.process = field.viewer(field.WEB, self.token, True)
            return True

    def close(self):
        with self.lock:
            self.closed = True
            if self.process is not None and self.process.poll() is None:
                pi_control.stop(self.process)


class TransferServer(uvicorn.Server):
    async def startup(self,sockets=None):
        await super().startup(sockets=sockets)
        if not self.started:
            return
        from server.main import app
        if not app.state.live_runtime.manual_transfer or app.state.field_station is not None:
            self.should_exit=True
            return
        secret=secrets.token_urlsafe(32)
        app.state.transfer_secret=secret
        self.resources.callback(setattr,app.state,'transfer_secret',None)
        viewer=SessionViewer(os.environ['AGV_TWIN_UNREAL_TOKEN'])
        self.resources.callback(viewer.close)
        app.state.session_viewer=viewer
        self.resources.callback(setattr,app.state,'session_viewer',None)
        try:
            viewer.reopen()
        except (OSError,RuntimeError,ValueError):
            print('Unreal 시작 실패 · 조회만 가능합니다.')
        try:
            opened=webbrowser.open('http://127.0.0.1:8790/control/#field-session='+secret)
        except (OSError,webbrowser.Error):
            opened=False
        if not opened:
            print('관제 탭 열기 실패 · 연결을 종료합니다.')
            self.should_exit=True


def start(*, use_key=False):
    settings=dotenv_values(session_ssh.SETTINGS, interpolate=False)
    cfg=select_vehicles(settings)
    field.ensure_unreal()
    # Retain all previous inventory reservations and unresolved orders.
    folder=field.ROOT/'.field/02/transfer'
    folder.mkdir(parents=True,exist_ok=True)
    if folder.resolve()!=folder:
        raise ValueError('세션 경로를 확인하세요.')
    with ExitStack() as resources:
        pi_control.check_ports(web_port=field.WEB)
        web=resources.enter_context(socket.socket())
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            web.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        web.bind((pi_control.HOST,field.WEB))
        config=folder/'live.json'
        if config.is_symlink():
            raise ValueError('설정 경로를 확인하세요.')
        config.write_text(json.dumps(cfg),encoding='utf8')
        primary = 'physical-2' if 'physical-2' in cfg['robots'] else 'physical-1'
        env=field.server_env(os.environ,secrets.token_urlsafe(32),robot=primary,slot='0'+primary[-1])
        for robot in cfg['robots']:
            env['AGV_JETSON_0' + robot[-1]]=robot
        env['AGV_LIVE_CONFIG']=str(config)
        for key in ('MQTT_USERNAME','MQTT_PASSWORD','MQTT_TLS_CA'):
            if os.environ.get(key) or settings.get(key):
                env[key]=os.environ.get(key) or settings[key]
        print('Pi MQTT 로그인 · 기체의 통합 수신기를 기다립니다. 운반 시 선반 관측도 필요합니다.')
        args = pi_control.ssh_args(settings)
        ssh_env = None
        if use_key:
            ssh_env, _ = resources.enter_context(session_ssh.unlocked())
            args = session_ssh.batch(args, ssh_env)
        tunnel=subprocess.Popen(args,env=ssh_env)
        resources.callback(pi_control.stop,tunnel)
        while not pi_control.listening(tunnel.pid,pi_control.TUNNEL):
            if tunnel.poll() is not None:
                raise RuntimeError('Pi 로그인 또는 MQTT 터널 연결 실패')
            time.sleep(.5)
        with isolated(env):
            server=TransferServer(uvicorn.Config('server.main:app',host=pi_control.HOST,port=field.WEB,
                workers=1,proxy_headers=False,access_log=False,log_level='warning',lifespan='on'))
            server.resources=resources
            server.run(sockets=[web])
