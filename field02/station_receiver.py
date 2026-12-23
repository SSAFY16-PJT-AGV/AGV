"""Attended SSH terminal for physical-2. This launcher never posts orders."""
import ast
import base64
import json
import os
import sqlite3
import re
import shlex
import subprocess
import sys
import time
import uuid
import zlib
from urllib.request import build_opener, ProxyHandler
from . import probe
from .post_view import remote_source, save_photo
from .receiver_stage import ORIGIN, arrival
from .transit_setup import _directory, read, require, sha
from .trial_console import save_result
from .active_station import active_folder


def check_station():
    opener = build_opener(ProxyHandler({}))
    def get(path):
        with opener.open('http://127.0.0.1:8790/'+path, timeout=3) as stream:
            return json.loads(stream.read(65536))
    s, u = get('status'), get('control/status')
    require(s['phase']=='WAIT' and s['broker'] is True and s['editor'] is True
            and s['robot']['id']=='AGV_02' and s['robot']['link']=='OFFLINE'
            and u['connected'] is True and u['ready'] is True and u['peers'] >= 1,
            '관제 또는 Unreal 대기 상태 확인 필요')


WEST_START='f3c4a266f43b470fbd7c402a367d8e71'


def west_session(root, station, *, web=False):
    folder=active_folder(root)
    if folder.name.startswith('station-'):
        current=json.loads(read(folder/'session.json'))
        session=current['session']
        require(session!=station['session'] and dict(current,session=station['session'])==station
                and not (folder/'STOP').exists() and not (folder/'STOP').is_symlink(),
                '주행 세션이 변경됐거나 긴급 정지 상태입니다.')
        journal=folder
        reset=folder/'west-session.json'
        if web and (reset.exists() or reset.is_symlink()):
            require(reset.resolve()==reset and reset.stat().st_size<=4096,'새 관제 세션 경로 확인 필요')
            info=json.loads(read(reset))
            require(isinstance(info,dict) and set(info)=={'previous','session'} and info['previous']==session
                    and isinstance(info['session'],str) and re.fullmatch('[a-f0-9]{16}',info['session'])
                    and info['session'] not in (session,station['session']), '새 관제 세션 확인 필요')
            session=info['session']
            journal=folder/session
            require(journal.is_dir() and journal.resolve()==journal,'새 지시 기록 경로 확인 필요')
        require(not any((journal/n).exists() or (journal/n).is_symlink()
                        for n in ('STOP','submitted.json','operator-n03.attempt','armed.json'))
                and not any(re.fullmatch('[a-f0-9]{16}',p.name) for p in journal.iterdir()),
                '이전 지시가 있거나 주행 세션이 변경됐습니다. 새 출발 상태를 확인하세요.')
        return session
    active=json.loads(read(root/'west-session.json'))
    if folder.name=='west-station':
        current=json.loads(read(folder/'session.json'))
        require(current['session'] not in (station['session'],active['session'])
                and dict(current,session=station['session'])==station and not (folder/'STOP').exists()
                and not (folder/'submitted.json').exists(), '새 관제 세션 확인 필요')
        active['session']=current['session']
    last=max((probe.STATE/'trials').iterdir(),key=lambda p:p.stat().st_ctime_ns)
    require(active['previous']==station['session'] and active['session']!=active['previous']
            and last.name==WEST_START and json.loads(read(last/'confirmed.json'))['stopped_confirmed'] is True
            and not (root/('armed-'+WEST_START+'.json')).exists(),'서향 출발 전제 확인 필요')
    return active['session']


def compact_source(src):
    """Omit comments and documentation to fit the Windows SSH command line."""
    tree = ast.parse(src, feature_version=(3,6))
    lines = src.splitlines(keepends=True)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module,ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)):
            if len(node.body)>1 and ast.get_docstring(node) is not None:
                doc = node.body.pop(0)
                for i in range(doc.lineno-1,doc.end_lineno):
                    lines[i] = ''
    short = ''.join(line for line in lines if line.strip() and not line.lstrip().startswith('#'))
    require(ast.dump(tree)==ast.dump(ast.parse(short,feature_version=(3,6))),
            'receiver source changed during packaging')
    return short


def command(ticket, trial, west=False, paired=False, web=False):
    root = _directory(ticket)
    if web:
        from .renew_pair import receipt
        require(west and paired and active_folder(root).name.startswith('station-'),'웹 전용 세션이 필요합니다.')
        rec=receipt(root)
    else:
        rec = json.loads(read(root/('west-receiver.json' if west else 'receiver.json')))
    pending=web and rec.get('pending') is True and 'ack' not in rec
    station = json.loads(read(root/'session/session.json'))
    meta = json.loads(read(root/'setup.json'))
    if west:
        station['session']=west_session(root,station,web=web)
        reference='ffc59b8a553db26f1d3fa7d067f8a16ad2f62557bd9dc7d95a3bbb0947138e90'
    else:
        reference=sha(arrival())
    require(meta['ticket']==ticket and meta['target_sha']==sha(probe.target().encode('ascii'))
            and re.fullmatch('[a-f0-9]{32}',trial) and re.fullmatch('station-[A-Za-z0-9_-]{8}',rec['folder'])
            and rec['proof']==reference and (pending or rec.get('ack')==[1,1]) and rec['motion'] is False
            and re.fullmatch('[a-f0-9]{64}',rec['archive'])
            and station['robot_id']=='physical-2' and station['slot']=='02'
            and re.fullmatch('[a-f0-9]{16}',station['session']), '수신기 검증 실패')
    for name in ('agv/nav/navigator.py','agv/link/controller.py','agv/runner.py','agv/turn_profile.py'):
        path = probe.ROOT/name
        require(rec['sources'][str(path.relative_to(probe.ROOT))]==sha(read(path)), '주행 코드 변경됨')
    head = 'SESSION_ID=%r\nTRIAL_ID=%r\nSOURCE_ID=%r\n'%(station['session'],trial,rec['archive'])
    files = ('n06_stop_proof','drive_watch','station_checks','station_vehicle')
    if west:
        head+='WEST_TRIP=True\n'
        files=('west_stop_proof','west_runner','drive_watch','station_checks','station_vehicle')
    if paired:
        require(west and active_folder(root).is_dir() and station['host']==meta['broker']
                and station['port']==28949 and sha(read(root/'session/tls.zip'))==meta['archive_sha'],
                '서향 주행용 장비 연결을 확인하세요.')
        hashes={n:sha(read(root/'session'/n)) for n in ('ca.crt','receiver.crt','relay.py')}
        head+='PAIRED_HASHES=%r\n'%hashes
        files=('paired_relay',)+files
    marker='attempted'
    if west and active_folder(root).name.startswith('station-'):
        marker='attempted-'+station['session']
    head+='ATTEMPT_MARKER=%r\n'%marker
    forward=[]
    if web:
        from .paired_relay import tunnel_args
        forward=tunnel_args(station['host'])
        relay=read(probe.ROOT/'field02/paired_relay.py').decode('utf8')
        # Run in the verified credentials directory, without modifying the Jetson install.
        helper=compact_source(relay.split('def verify_mqtt_subscriptions(')[0])+'\ntunnel_main(sys.argv[1])\n'
        ast.parse(helper, feature_version=(3,6))
        head+='WEB_OPERATOR=True\nCHECK_SUBSCRIPTIONS=True\n'
        head+='TUNNEL_HOST=%r\nTUNNEL_SOURCE=%r\n'%(station['host'],helper)
        # The SSH command also contains the relay for its child. Share the
        # exact prefix instead of embedding two copies of the TLS handlers.
        head+="exec(TUNNEL_SOURCE.rsplit('\\ntunnel_main(',1)[0])\n"
        head+="import time\nprint('FIELD_CLOCK',int(time.time()),flush=True)\n"
        files=files[:-1]+('team_continuity','team_steering','d08_exit')+files[-1:]
    parts = [read(probe.ROOT/'field02'/(n+'.py')).decode('utf8') for n in files]
    if web:
        require(files[0]=='paired_relay','relay bundle missing')
        parts[0]='def verify_mqtt_subscriptions('+relay.split('def verify_mqtt_subscriptions(',1)[1]
        # The non-web, pivot-only bench routine cannot run in a web session.
        # Keep the web/West guard in station_run and all mapped turn checks.
        require(west and files[-1]=='station_vehicle','unexpected web bundle')
        a=parts[-1].index('def pivot_only(')
        b=parts[-1].index('def west_leg(',a)
        parts[-1]=parts[-1][:a]+parts[-1][b:]
    src = head+remote_source()+'\n'.join(map(compact_source,parts) if web else parts)
    ast.parse(src, feature_version=(3,6))
    # Base85 keeps the web receiver below the Windows SSH command-line limit.
    body = (base64.b85encode if web else base64.b64encode)(zlib.compress(src.encode('utf8'),9)).decode('ascii')
    decoder = 'b85decode' if web else 'b64decode'
    bootstrap = "import base64,zlib;exec(compile(zlib.decompress(base64.%s('%s')),'station_vehicle.py','exec'))"%(decoder,body)
    remote = ('cd "$HOME/AGV-Integrated-02/transit-'+ticket+'/'+rec['folder']+'" && '
              'test ! -e '+marker+' && test "$(cat agv/config/robot_id)" = physical-2 && '
              'unset PYTHONPATH PYTHONHOME && export PYTHONIOENCODING=utf8 && exec python3 -Bu -c '+shlex.quote(bootstrap))
    require(len(remote)<30000, '원격 명령 길이 초과')
    return ['ssh.exe','-tt','-e','none','-o','StrictHostKeyChecking=yes',
            '-o','ForwardAgent=no','-o','HostKeyAlgorithms=ssh-ed25519','-o','ConnectTimeout=35',
            '-o','ServerAliveInterval=10','-o','ServerAliveCountMax=4',*forward,probe.target(),remote]


def run(ticket, west=False, paired=False):
    root = _directory(ticket)
    check_station()
    trial = uuid.uuid4().hex
    active=active_folder(root)
    args = command(ticket,trial,west,paired)
    if paired and os.environ.get('AGV_DRIVE_02_KEY')=='1':
        from server.tools import session_ssh
        args=session_ssh.batch(args)
    require(active==active_folder(root),'관제 세션이 변경됐습니다.')
    origin=WEST_START if west else ORIGIN
    marker=root/('armed-'+origin+'.json')
    if west and active.name.startswith('station-'):
        marker=active/'armed.json'
        origin='operator_N06_west'
    folder = root/('check-'+trial)
    folder.mkdir()
    result = ready = False
    print('N06 위치 검사 후 현장 확인 시에만 서버 명령을 대기합니다.',flush=True)
    with subprocess.Popen(args, stdout=subprocess.PIPE) as ssh:
        for raw in ssh.stdout:
            line = raw.decode('utf8',errors='replace').strip()
            if line.startswith('TEAM_READY ') and not ready:
                ready = True
                with marker.open('x') as lock:
                    json.dump(dict(trial=trial,origin=origin,received=time.time()),lock)
                fresh = probe.STATE/'trials'/trial
                fresh.mkdir()
                folder = fresh
            if line.startswith('TEAM_RESULT '):
                report = json.loads(line.split(' ',1)[1])
                require(ready and not result and report['trial_id']==trial
                        and (report['action']=='server_west' if west else
                             report['action']=='server_pivot' and report['pivot_command']==[-.22,.22]), '결과 확인 필요')
                save_result(folder,report,'N03')
                result = True
                if west:
                    try:
                        from .trial_log import read_evidence, record
                        record(read_evidence(folder/'evidence.json'))
                    except (OSError,ValueError,RuntimeError,sqlite3.Error) as error:
                        print('로컬 결과 저장됨. 관제 작업 기록 보류',type(error).__name__,flush=True)
                print('제동 명령 전송', report['reason'], '영상 움직임', report['motion_detected'],
                      '소요 초', report.get('elapsed_s',report.get('command_span_s')),flush=True)
            elif line.startswith('AGV_STOP_PHOTO '):
                save_photo(folder,line)
            elif line and len(line)<360:
                print(line,flush=True)
                if line.startswith(('TEAM_READY','RuntimeError:','ValueError:','Traceback','File ','ImportError:','AttributeError:','TypeError:','ModuleNotFoundError:')):
                    with (folder/'status.txt').open('a',encoding='utf8') as out:
                        out.write(line+'\n')
        code = ssh.wait()
    (folder/'exit.txt').write_text(str(code),encoding='ascii')
    if not result:
        print('결과 없음. 현장에서 정지 확인 후 재시작하지 마세요.')
    return 0 if result and code==0 else 1


if __name__=='__main__':
    sys.exit(run(sys.argv[1],sys.argv[2:]==['--west']))
