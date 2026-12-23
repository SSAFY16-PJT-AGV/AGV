"""Stage a fresh software snapshot and subscribe without publishing or driving."""
import hashlib
import json
import re
import sys
import subprocess
import time
import traceback
from . import probe, stage
from .transit_setup import _directory, read, require, sha

ORIGIN='e48b1cac46ce55ab98d03f7f16bf2652'


def arrival():
    trials=probe.STATE/'trials'
    src=trials/ORIGIN
    require(max(trials.iterdir(),key=lambda p:p.stat().st_ctime_ns)==src and not src.is_symlink(),
            'N06 정차 이후 다른 시험이 있습니다.')
    proof=json.loads(read(src/'arrival.json'))
    report=json.loads(read(src/'result.json'))
    require(proof['trial_id']==ORIGIN and proof['target']=='N06' and proof['robot']=='physical-2'
            and all(proof[k] is True for k in ('motion_detected','stopped_confirmed',
                                               'stop_commanded','reached_confirmed'))
            and report['estimated_mm']==110.6 and report['stop_commanded'] is True
            and report['reason']=='N06 offset stop; verify actual position',
            'N06 정차 기록 불일치')
    return read(src/'last.jpg')


INSTALL=r"""
import hashlib, io, json, os, sys, subprocess, tempfile, zipfile
from pathlib import Path
os.umask(0o077)
def check(ok):
    if not ok:
        raise RuntimeError('receiver validation failed')
base=Path.home()/'AGV-Integrated-02'
session=base/('transit-'+ticket)
check(session.resolve()==session and session.is_dir())
check((base/release/'agv/config/robot_id').read_text().strip()=='physical-2')
check(os.environ.get('AGV_ROBOT_ID','physical-2')=='physical-2')
check(hashlib.sha256((session/'tls.zip').read_bytes()).hexdigest()==tls)
raw=sys.stdin.buffer.read(size)
ref=sys.stdin.buffer.read(photo_size)
check(hashlib.sha256(raw).hexdigest()==digest and hashlib.sha256(ref).hexdigest()==photo_sha)
root=Path(tempfile.mkdtemp(prefix='station-',dir=str(session)))
os.chdir(str(root))
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    for name in z.namelist():
        p=Path(name)
        check(not p.is_absolute() and '..' not in p.parts and p.parts[0] in
              ('agv','maps','paho','paho_mqtt-1.6.1.dist-info'))
        p.parent.mkdir(parents=True,exist_ok=True)
        data=z.read(name)
        if name.endswith('.py'):
            compile(data,name,'exec')
        with p.open('xb') as out:
            out.write(data)
        check(p.read_bytes()==data)
Path('agv/config/robot_id').write_text('physical-2\n')
Path('reference.jpg').write_bytes(ref)
Path('source.sha256').write_text(digest)
sys.path.insert(0,str(root))
import time, cv2
from agv import robotcfg
from agv.nav.navigator import ConfirmedStart, ConfirmedWestStart, Navigator
from agv.link import LinkController
from agv.tools.drive_02 import check_identity, measurements, read_profile
from agv.runner import ExploreRunner
import paho.mqtt.client as mqtt
check_identity(True)
cfg=robotcfg.resolve(robot='physical-2').cfg
check(not measurements(read_profile())[1] and cfg['arm']['servo_angles'] is None)
check(cfg['patch']['length_mm']==150 and cfg['link']['resume_after_reconnect'] is False)
check(cv2.imread('reference.jpg').shape==(240,320,3))
topics=['agv/physical-2/order','agv/physical-2/hold']
acks=[]
unexpected=[]
def connected(c,u,flags,rc):
    if rc==0:
        c.subscribe([(t,1) for t in topics])
client=mqtt.Client(client_id='probe-'+ticket[:12],clean_session=True)
client.on_connect=connected
client.on_subscribe=lambda c,u,mid,q:acks.extend(q)
client.on_message=lambda c,u,msg:unexpected.append(msg.topic)
start=time.monotonic()
client.connect('127.0.0.1',28959,keepalive=8)
try:
    while not acks and time.monotonic()-start<10:
        check(client.loop(timeout=.1)==0)
    check(acks==[1,1] and not unexpected)
finally:
    client.disconnect()
print(json.dumps(dict(folder=root.name,archive=digest,proof=photo_sha,ack=acks,
                      motion=False,elapsed=round(time.monotonic()-start,3))))
"""


def install(ticket, west=False):
    root=_directory(ticket)
    receipt=root/('west-receiver.json' if west else 'receiver.json')
    meta=json.loads(read(root/'setup.json'))
    public=json.loads(read(root/'staged.json'))
    require(ticket==meta['ticket']==public['ticket'] and public['archive_sha']==meta['archive_sha']
            and meta['target_sha']==sha(probe.target().encode('ascii'))
            and re.fullmatch('[a-f0-9]{7,40}-[a-zA-Z0-9_-]{8}',meta['release'])
            and not receipt.exists(),'수신기 준비 파일 확인 필요')
    if west:
        trials=probe.STATE/'trials'
        last=max(trials.iterdir(),key=lambda p:p.stat().st_ctime_ns)
        require(last.name=='f3c4a266f43b470fbd7c402a367d8e71'
                and json.loads(read(last/'confirmed.json'))['stopped_confirmed'] is True,
                '34번 정차 확인 필요')
        photo=read(trials/'911ee2b117244195ac96168f15ac4eec'/'last.jpg')
        red=read(trials/'157f3f4a617f449095efba27d24f68de'/'last.jpg')
        require(sha(red)=='c85db9a8229ae65dcde3408728b1846ef28c7e86e8067395a999976277172722'
                and sha(photo)=='ffc59b8a553db26f1d3fa7d067f8a16ad2f62557bd9dc7d95a3bbb0947138e90',
                '서향 출발·정차 사진 불일치')
    else:
        photo,red=arrival(),b''
    data=stage.bundle()
    values=dict(ticket=ticket,release=meta['release'],tls=meta['archive_sha'],
                size=len(data),digest=sha(data),photo_size=len(photo),photo_sha=sha(photo))
    prefix=''.join('%s=%r\n'%(k,v) for k,v in values.items())
    print('Jetson 2 · 새 주행 폴더 검증과 명령/정지 구독 확인만 실행합니다.',flush=True)
    program=INSTALL
    if west:
        program=program.replace("ref=sys.stdin.buffer.read(photo_size)",
            "ref=sys.stdin.buffer.read(photo_size)\nred=sys.stdin.buffer.read(%d)\ncheck(hashlib.sha256(red).hexdigest()==%r)"%(len(red),sha(red)))
        program=program.replace("Path('reference.jpg').write_bytes(ref)",
            "Path('reference.jpg').write_bytes(ref)\nPath('red.jpg').write_bytes(red)")
    wire=data
    if west:
        from .delta_stage import delta_install
        previous=json.loads(read(root/'receiver.json'))
        require(previous['motion'] is False and previous['ack']==[1,1], '32번 확인 기록 필요')
        wire,program=delta_install(data,program,previous['folder'])
        program=program.replace('wire=sys.stdin.buffer.read(delta_size)',
                                "print('SSH OK. Receiving updates.',file=sys.stderr,flush=True)\nwire=sys.stdin.buffer.read(delta_size)")
        program=program.replace('root=Path(tempfile.mkdtemp',
                                "print('Files verified. Checking MQTT.',file=sys.stderr,flush=True)\nroot=Path(tempfile.mkdtemp")
        print('전송량 %d -> %d bytes (사진 포함)'%(len(data)+len(red)+len(photo),
                                               len(wire)+len(red)+len(photo)),flush=True)
    response=probe.remote(prefix+program,wire+photo+red)
    require(response['motion'] is False and response['ack']==[1,1]
            and response['archive']==sha(data) and response['proof']==sha(photo)
            and re.fullmatch('station-[a-zA-Z0-9_-]{8}',response['folder']),'수신기 확인 실패')
    response['sources']={str(p.relative_to(probe.ROOT)):sha(p.read_bytes())
                         for p in (probe.ROOT/'agv/nav/navigator.py',probe.ROOT/'agv/link/controller.py',
                                   probe.ROOT/'agv/runner.py',probe.ROOT/'agv/turn_profile.py')}
    with receipt.open('x') as f:
        json.dump(response,f)
    print('MQTT order & hold subscriptions OK',response['elapsed'],'s')


if __name__=='__main__':
    ticket=sys.argv[1]
    log=_directory(ticket)/'install-status.txt'
    def note(text):
        with log.open('a',encoding='utf8') as f:
            print(time.strftime('%H:%M:%S'),text,file=f)
        print(text,flush=True)
    note('Starting receiver install. No motion.')
    try:
        install(ticket,sys.argv[2:]==['--west'])
    except subprocess.CalledProcessError as e:
        note('SSH exit '+str(e.returncode)+'. No driving commands sent.')
        sys.exit(1)
    except Exception as e:
        note(type(e).__name__+' '+str(e)[:240])
        sys.exit(1)
    note('Receiver validated.')
