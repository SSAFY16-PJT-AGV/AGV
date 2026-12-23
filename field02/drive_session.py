"""Entry from the existing AGV menu. Pi, TeamServe and Jetson share one session."""
from contextlib import nullcontext
from datetime import datetime
import json
import re
import ssl
import sys
import time
from . import probe, transit_station, west_station
from .active_station import active_folder
from .transit_setup import _directory, _preflight, read, require, sha
from .renew_pair import has_receipt, receipt
from .web_bridge import WebBridge
from server.tools import pi_control, session_ssh


def pairing(state):
    choices=[]
    for root in state.glob('transit-*'):
        if (not re.fullmatch('transit-[a-f0-9]{32}',root.name)
                or root.resolve()!=root or not has_receipt(root)):
            continue
        ticket=root.name[8:]
        data=json.loads(read(root/'setup.json'))
        cfg=json.loads(read(root/'session/session.json'))
        if (data['ticket']!=ticket or cfg.get('slot')!='02' or cfg.get('robot_id')!='physical-2'
                or data['target_sha']!=sha(probe.target().encode('ascii'))
                or data['archive_sha']!=sha(read(root/'session/tls.zip'))
                or cfg['host']!=data['broker']):
            continue
        cert=ssl._ssl._test_decode_cert(str(root/'session/receiver.crt'))
        expiry=ssl.cert_time_to_seconds(cert['notAfter'])
        if ssl.cert_time_to_seconds(cert['notBefore'])<=time.time()<expiry-180:
            receipt(root)  # Verified receipt or a fresh, bound subscription check.
            choices.append((ticket,data['broker'],expiry))
    require(len(choices)==1,'유효한 2번 장비 연결이 하나 필요합니다. 만료 시 장비 주소를 확인한 뒤 02R으로 갱신하세요.')
    return choices[0]



def start(*, use_key=False):
    ticket,broker,expiry=pairing(probe.STATE)
    root=_directory(ticket)
    print('2호기 · 빈 차 주행 · N01~N08 중 목적지 선택')
    print('장비 인증서 만료',datetime.fromtimestamp(expiry).strftime('%Y-%m-%d %H:%M'))
    print('대기 중인 주문은 이어서 실행하지 않습니다. 이전 시험의 실제 정차 상태를 확인하세요.')
    require(sys.stdin.isatty() and sys.stdout.isatty(),'직접 실행하는 터미널이 필요합니다.')
    require(not (active_folder(root)/'STOP').exists(),'기존 비상 정지 상태를 먼저 확인하세요.')
    _preflight(broker)
    with (session_ssh.unlocked() if use_key else nullcontext((None,None))) as (auth,_agent):
        launch(ticket,auth)


def launch(ticket,auth=None):
    def serve():
        folder=west_station.provision(ticket,select=True)
        bridge=WebBridge(ticket,folder,auth=auth)
        print('주행 관제와 Unreal을 준비합니다. 주행 명령은 관제 웹에서만 입력하세요.')
        print('전방 자동제동 없음 · 이상 시 즉시 현장에서 전원을 차단하세요.',flush=True)
        transit_station.run(folder,viewer=True,bridge=bridge)

    try:
        transit_station.check_observer()
    except OSError:
        # Parent owns the tunnel only when it started the Pi observer.
        print('Pi와 Jetson의 로그인 안내를 이 창에서 확인하세요.',flush=True)
        pi_control.run(live=True,risk_slot='02',on_ready=serve,return_after_ready=True,
                       ssh_builder=(lambda args: session_ssh.batch(args,auth)) if auth else None,
                       ssh_env=auth)
    else:
        serve()
