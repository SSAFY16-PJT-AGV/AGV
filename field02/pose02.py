"""Supervised return of the physical-2 camera base to its measured drive pose."""
import json
import sys
import time
from pathlib import Path


def check(condition, msg):
    if not condition:
        raise RuntimeError(msg)


def pan(sdk, exclusive, frame, read, hold, confirmed):
    """Only the particular observed, torque-off neutral pose is supported."""
    check(confirmed is True and exclusive(), 'no confirmation or bus busy')
    deadline=time.monotonic()+3.
    def verify(torque,goal,stationary=True):
        rows=read(sdk,exclusive)
        check(exclusive() and time.monotonic()<deadline, 'stale read')
        for i,n in enumerate((509,474,484,651,627),1):
            r=rows[i]
            check(not r['fault'] and r['voltage']>55 and (r['drive']&1023)<300,
                  'voltage, drive or servo fault')
            if i!=1:
                check(not r['moving'] and r['torque']==0 and abs(r['position']-n)<=3,
                      'other axis changed')
        r=rows[1]
        check(r['torque']==torque and r['goal']==goal and 488<=r['position']<=510 and
              (not stationary or (not r['moving'] and r['position']==goal)), 'check base position')
        return r
    frame()
    verify(0,509)
    print('Base verified. Setting speed.', flush=True)
    sdk.write_word(1,46,60,time.monotonic,time.monotonic()+.5)
    check(verify(0,509)['speed']==60, 'speed not set')
    check(sdk.packet.write1ByteTxRx(sdk.port,1,40,1)==(0,0), 'base torque unconfirmed')
    time.sleep(.12)
    frame()
    check(verify(1,509)['speed']==60,'base not held')
    print('Base held at 509. Axis 1 only.',flush=True)
    deadline=time.monotonic()+1.6
    try:
        sdk.write_word(1,42,491,time.monotonic,time.monotonic()+.5)
        previous=509
        while time.monotonic()<deadline:
            row=verify(1,491,False)
            check(row['speed']==60 and row['position']<=previous+2,'unexpected motion')
            previous=row['position']
            if not row['moving'] and abs(previous-491)<=3:
                print('PAN_RESULT encoder',previous,flush=True)
                return
            time.sleep(.04)
        raise RuntimeError('base motion timeout')
    except BaseException:
        if exclusive():
            print('PAN_RESULT hold',hold(sdk,1,491),flush=True)
        raise


def remote_pan():
    import cv2
    import fcntl
    import select
    import termios
    from agv import robotcfg
    from agv.hw import open_camera
    from agv.tools import drive_02
    from agv.tools.teach_shelf import read_bus, capture, read_positions
    from agv.task.servo_hold import hold_current_position
    drive_02.check_identity(True)
    check(sys.stdin.isatty() and Path('source.sha256').read_text()==ARCHIVE, 'check installation')
    pose,missing=drive_02.measurements(drive_02.read_profile())
    check(not missing and pose=={'1':-4.4,'5':24.8},'drive profile mismatch')
    with Path('source.sha256').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        camera=open_camera('gst',robotcfg.resolve(robot='physical-2').cfg['camera'])
        try:
            last = [None,0]
            with read_bus() as (sdk,exclusive):
                import base64
                def snapshot(label):
                    pic=camera.read()
                    ok,jpg=cv2.imencode('.jpg',pic,[cv2.IMWRITE_JPEG_QUALITY,95])
                    if ok:
                        print(label+' '+base64.b64encode(jpg.tobytes()).decode('ascii'),flush=True)
                def frame():
                    check(exclusive(),'bus ownership changed')
                    view=camera.read()
                    stamp=time.monotonic()
                    check(view is not None and view.shape==(240,320,3),'camera missing')
                    ok,jpeg=cv2.imencode('.jpg',view)
                    raw=jpeg.tobytes()
                    check(ok and raw!=last[0],'stale camera')
                    last[:]=[raw,last[1]+1]
                    return dict(jpeg=raw,sequence=last[1],received_at=stamp)
                frame()
                before=capture(sdk,exclusive)
                print('Before',before['ticks'],'torque',before['torque'],flush=True)
                pos=before['ticks']['1']
                state=read_positions(sdk,exclusive)[1]
                print('Base',state,flush=True)
                snapshot('BEFORE_PIC')
                if abs(pos-491)<=13:
                    print('Base within drive range. No command.',flush=True)
                    return
                check(pos==509 and state['torque']==0 and state['goal']==509 and state['speed']==0,
                      'position changed, no command')
                termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
                print('Stopped, empty, arm clear, cutoff ready. Type pan to enable and align axis 1 only (90 s).',pos,'-> 491',flush=True)
                end=time.monotonic()+90
                if not (select.select([sys.stdin],[],[],90)[0] and input().strip().lower()=='pan'
                        and time.monotonic()<end):
                    print('Base canceled. No command.',flush=True)
                    return
                pan(sdk,exclusive,frame,read_positions,hold_current_position,True)
                after=capture(sdk,exclusive)
                check(abs(after['ticks']['1']-491)<=3 and after['torque']['1']==1,'verify final hold')
                print('PAN_AFTER',after['ticks'],after['degrees'],flush=True)
                snapshot('AFTER_PIC')
        finally:
            camera.close()


def launch():
    import ast
    import base64
    import re
    import shlex
    import subprocess
    import zlib
    from urllib.request import build_opener, ProxyHandler
    from . import probe
    from .drive_session import pairing
    from .renew_pair import receipt
    from .transit_setup import _directory
    from .active_station import active_folder
    from .web_bridge import History
    ticket,_,_=pairing(probe.STATE)
    root=_directory(ticket)
    rec=receipt(root)
    check(re.fullmatch('station-[A-Za-z0-9_-]{8}',rec['folder']) and
          re.fullmatch('[a-f0-9]{64}',rec['archive']),'station not verified')
    with build_opener(ProxyHandler({})).open('http://127.0.0.1:8790/status',timeout=2) as stream:
        state=json.load(stream)
    check(state['phase']=='WAIT' and state['sent'] is False and state['robot']['link']=='OFFLINE'
          and state['robot']['id']=='AGV_02','drive receiver must be inactive')
    session=json.loads((active_folder(root)/'session.json').read_bytes())['session']
    journal=History(probe.STATE/'drive-history.jsonl',session)
    from .post_view import save_photo
    folder=probe.STATE/('base-'+str(time.time_ns()))
    folder.mkdir()
    source=Path(__file__).read_text(encoding='utf8').split('def launch():')[0]
    source+='\nARCHIVE=%r\n'%rec['archive']
    source+="""
try:
    remote_pan()
except BaseException as e:
    import traceback
    print('Base error',type(e).__name__,str(e)[:140],
          [(t.name,t.lineno) for t in traceback.extract_tb(e.__traceback__)[-4:]],flush=True)
    sys.exit(1)
"""
    ast.parse(source,feature_version=(3,6))
    body=base64.b64encode(zlib.compress(source.encode('utf8'))).decode('ascii')
    boot="import base64,zlib;exec(zlib.decompress(base64.b64decode('%s')))"%body
    remote=('cd "$HOME/AGV-Integrated-02/transit-'+ticket+'/'+rec['folder']+'" && '
            'unset PYTHONPATH PYTHONHOME && exec python3 -Bu -c '+shlex.quote(boot))
    print('Jetson 02 · 바퀴 정지 · 1번 받침만 주행 자세로 복귀합니다. 이상 시 즉시 전원을 차단하세요.')
    with subprocess.Popen(['ssh.exe','-tt','-e','none','-o','StrictHostKeyChecking=yes',
                           '-o','ForwardAgent=no','-o','HostKeyAlgorithms=ssh-ed25519',
                           '-o','ConnectTimeout=30',probe.target(),remote],stdout=subprocess.PIPE) as child:
        for raw in child.stdout:
            line=raw.decode('utf8','replace').strip()
            if line.startswith(('BEFORE_PIC ','AFTER_PIC ')):
                label,data=line.split(' ',1)
                try:
                    (folder/label).mkdir()
                    save_photo(folder/label,'AGV_STOP_PHOTO '+data)
                except (OSError,ValueError):
                    print('카메라 정지 화면 저장 실패')
            if line.startswith(('Before ', 'Base ', 'Stopped,', 'AXES ', 'PAN_', 'RuntimeError:', 'ImportError:',
                                'ModuleNotFoundError:', 'BlockingIOError:', 'ValueError:')):
                print(line,flush=True)
                journal.write('pan',line[:400])
                if line.startswith('Stopped,'):
                    print('\n▶ 지금 이 창에 영문 pan 입력 후 Enter (90초)\n'
                          '  정차·팔 주변 확보·즉시 전원 차단이 가능할 때만 입력하세요.\n'
                          '  1번 받침만 약 3.8도 회전합니다. 취소는 빈 줄에서 Enter입니다.\n',flush=True)
        code=child.wait()
        if code:
            journal.write('pan','SSH 종료 '+str(code))
        check(code==0,'결과 미확인 · 기체를 확인하고 재실행하지 마세요.')


if __name__=='__main__':
    try:
        launch()
    except (OSError,RuntimeError,ValueError) as exc:
        print(str(exc))
        sys.exit(1)
