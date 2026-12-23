"""One attended alignment from the measured 33 stop, with no MQTT order replay."""
import ast
import base64
import inspect
import json
import re
import shlex
import subprocess
import uuid
import zlib
import cv2
import numpy as np
from . import probe, approach, station_vehicle
from .post_view import remote_source, save_photo
from .trial_console import save_result
from .transit_setup import _directory, read, require, sha

PREVIOUS='7b8d5d5df57344b0aeffc37b8ba7dd7c'
PHOTO='b0ba51359a0018634ef15f04d9d27718955fc444e5cb6904453bce5c0e295fdb'


def thumbnail(frame):
    return cv2.resize(cv2.cvtColor(frame[56:226,12:308],cv2.COLOR_BGR2GRAY),
                      (40,24),interpolation=cv2.INTER_AREA)


def axis(frame):
    # The westbound mainline is the leftmost long stripe below the J06 fork.
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    xx=[]
    for y in (165,175,185,195,205,215,225):
        line=gray[y,20:285]
        dark=(line < min(125.,np.percentile(line,72)*.69)).astype(np.int16)
        cuts=np.diff(np.r_[0,dark,0])
        xs=[20+(a+b-1)*.5 for a,b in zip(np.where(cuts==1)[0],np.where(cuts==-1)[0])
            if 11<=b-a<=51 and a>1 and b<263]
        if len(xs)!=1:
            return None
        xx.append(xs[0])
    if max(xx)-min(xx)>47 or max(abs(a-b) for a,b in zip(xx,xx[1:]))>12:
        return None
    return float(np.median(xx))


REMOTE="""
import os, time, select, sys, signal, termios, threading, cv2, numpy as np, json
from pathlib import Path
from agv import arm, robotcfg
from agv.tools import drive_02
from agv.hw import make_motors, open_camera
from agv.runner import StallGuard, STALL_DEFAULT
from base64 import b64decode
def interrupt(*args):
    raise KeyboardInterrupt()
signal.signal(signal.SIGHUP,interrupt)
signal.signal(signal.SIGTERM,interrupt)
os.umask(0o077)
require=ensure
ref=np.frombuffer(b64decode(REFERENCE),np.uint8).reshape((24,40))
def verify(cam):
    for i in range(6):
        frame=cam.read()
        require(frame.shape==(240,320,3),'missing camera')
        sample=thumbnail(frame)
        require(np.corrcoef(sample.flatten(),ref.flatten())[0,1]>.87
                and cv2.absdiff(sample,ref).mean()<24 and axis(frame) is None,
                'N06 side image changed')
    return frame.copy()
def go():
    ensure(Path('attempted').read_text()==PRIOR and not Path('second-turn').exists(),'prior turn mismatch')
    cfg=configuration()
    cam=open_camera('gst',cfg['camera'])
    try:
        for i in range(12): cam.read()
        verify(cam)
        require(sys.stdin.isatty() and sys.stdout.isatty(),'local input required')
        termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
        print('Clear the route. Empty vehicle, full sweep and cutoff ready. LEFT ONLY up to 8 seconds.',flush=True)
        print('Enter turn in 60 s. No forward travel or arm.',flush=True)
        require(select.select([sys.stdin],[],[],60)[0] and input().strip().lower()=='turn','cancelled')
        require(configuration()==cfg,'camera changed')
        motors=make_motors(cfg)
        motors.stop()
        stall=StallGuard(STALL_DEFAULT)
        prev=verify(cam)
        with Path('second-turn').open('x') as f: f.write(TRIAL)
        print('ALIGN_BEGIN '+TRIAL,flush=True)
        trace=[]
        count=hits=0
        moved=left=False
        start=None
        cmd=(0.,0.)
        reason='interrupted'
        limit=Limit(motors,8.)
        last=limit.start
        try:
            while True:
                frame=cam.read()
                now=time.monotonic()
                require(0.<now-last<.15 and frame.shape==(240,320,3) and not np.array_equal(frame,prev),'camera stall')
                last,prev=now,frame.copy()
                stall.update(frame,cmd)
                require(not stall.stalled,'turn stalled')
                diff=cv2.absdiff(thumbnail(frame),ref).mean()
                hits=hits+1 if count>0 and diff>18 else 0
                moved=moved or hits>=3
                x=axis(frame)
                if count%4==0:
                    trace.append([round(now-limit.start,3),round(float(diff),2),x])
                if x is not None and moved:
                    if x<133: left=True
                    if left and x>=156:
                        reason='stripe acquired; check west heading' if x<=184 else 'stripe passed center'
                        break
                    require(not (now-limit.start>2 and 149<=x<=200 and not left),'ambiguous stripe')
                cmd=(-.22,.22)
                if start is None: start=time.monotonic()
                limit.send(*cmd)
                count+=1
        except Exception as exc:
            reason=str(exc)
        finally:
            end=time.monotonic()
            limit.close()
            motors.stop()
            result=dict(action='align_west',trial_id=TRIAL,prior=PRIOR,turn_side='left',angle_sensor=False,
                        motion_detected=moved,stop_commanded=True,reason=reason,command_count=count,
                        turn_trace=trace,pivot_command=[-.22,.22],from_left=left,
                        command_span_s=round(min(limit.start+8.,limit.last+.15,end)-start,4) if count else 0.)
            raw=json.dumps(result)
            Path('align.json').write_text(raw)
            print('ALIGN_RESULT '+raw,flush=True)
            time.sleep(.35)
            cam.read()
            after_stop_photo([(0.,cam.read())])
    finally:
        cam.close()
go()
"""


def command(ticket,trial):
    root=_directory(ticket)
    base=probe.STATE/'trials'
    recent=max(base.iterdir(),key=lambda d:d.stat().st_ctime_ns)
    rec=json.loads(read(root/'receiver.json'))
    confirmed=json.loads(read(recent/'confirmed.json'))
    report=json.loads(read(recent/'result.json'))
    ref=read(recent/'last.jpg')
    require(recent.name==PREVIOUS==confirmed['trial_id']==report['trial_id'] and sha(ref)==PHOTO
            and confirmed['stopped_confirmed'] and confirmed['motion_detected'] and not confirmed['reached_confirmed']
            and report['command_span_s']==7.9719 and report['stop_commanded'] and report['action']=='server_pivot'
            and report['pivot_command']==[-.22,.22] and report['watch_reason']=='drive deadline'
            and re.fullmatch('station-[a-zA-Z0-9_-]{8}',rec['folder'])
            and json.loads(read(root/'setup.json'))['target_sha']==sha(probe.target().encode('ascii')),
            '이전 정차 기록 불일치')
    img=cv2.imdecode(np.frombuffer(ref,np.uint8),cv2.IMREAD_COLOR)
    require(axis(img) is None,'unexpected through stripe')
    src='REFERENCE=%r\nPRIOR=%r\nTRIAL=%r\n'%(base64.b64encode(thumbnail(img)).decode('ascii'),PREVIOUS,trial)
    src+='\n'.join(inspect.getsource(fn) for fn in (station_vehicle.ensure,station_vehicle.configuration,
                                                     thumbnail,axis,approach.Limit))
    src+=remote_source()+REMOTE
    ast.parse(src,feature_version=(3,6))
    body=base64.b64encode(zlib.compress(src.encode())).decode('ascii')
    program="import base64,zlib;exec(compile(zlib.decompress(base64.b64decode('%s')),'align_west.py','exec'))"%body
    remote=('cd "$HOME/AGV-Integrated-02/transit-'+ticket+'/'+rec['folder']+'" && '
            'unset PYTHONPATH PYTHONHOME && export PYTHONIOENCODING=utf8 && exec python3 -Bu -c '+shlex.quote(program))
    return ['ssh.exe','-tt','-e','none','-o','StrictHostKeyChecking=yes','-o','ForwardAgent=no',
            '-o','HostKeyAlgorithms=ssh-ed25519','-o','ConnectTimeout=30','-o','ServerAliveInterval=5',
            '-o','ServerAliveCountMax=2',probe.target(),remote]


def main(ticket):
    trial=uuid.uuid4().hex
    args=command(ticket,trial)
    folder=_directory(ticket)/('align-'+trial)
    folder.mkdir()
    with subprocess.Popen(args,stdout=subprocess.PIPE) as ssh:
        for raw in ssh.stdout:
            line=raw.decode('utf8',errors='replace').strip()
            if line=='ALIGN_BEGIN '+trial:
                folder=probe.STATE/'trials'/trial
                folder.mkdir()
            elif line.startswith('ALIGN_RESULT '):
                report=json.loads(line.split(' ',1)[1])
                require(report['trial_id']==trial==folder.name,'invalid trial')
                save_result(folder,report,'N03')
                print(report['reason'],report['command_span_s'],'s',flush=True)
            elif line.startswith('AGV_STOP_PHOTO '):
                save_photo(folder,line)
            elif 0<len(line)<320:
                print(line,flush=True)
                if line.startswith(('RuntimeError:','ValueError:','TypeError:','NameError:','Clear the route')):
                    with (folder/'status.txt').open('a',encoding='utf8') as f:
                        print(line,file=f)
        code=ssh.wait()
    (folder/'exit.txt').write_text(str(code))


if __name__=='__main__':
    import sys
    main(sys.argv[1])
