"""One supervised 5-axis tilt OR 1-axis neutral trial. No drive or profile writes."""
import sys
import time
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def validate(rows, baseline, active=5):
    require(set(rows)==set(baseline)==set(range(1,6)), 'incomplete snapshot')
    for axis, row in rows.items():
        require(not row['fault'] and row['voltage'] > 55 and (row['drive'] & 1023) < 300,
                'axis fault, voltage or load')
        if axis != active:
            old = baseline[axis]
            require(not row['moving'] and abs(row['position']-old['position']) <= 2
                    and row['torque'] == old['torque'] and row['goal'] == old['goal'],
                    'axis %s changed: %s -> %s'%(axis,old,row))
    return rows[active]


def adjust(sdk, exclusive, read, hold, baseline, confirmed, axis=5, drive_pan=False):
    require(confirmed is True and exclusive(), 'no permission or busy port')
    require(axis in (1,5), 'invalid axis')
    lo,hi,target = (464,560,512) if axis==1 else (602,632,606)
    if drive_pan:
        require(axis==1 and 510<=baseline[1]['position']<=514, 'expected neutral base')
        lo,hi,target=487,516,491
    end = time.monotonic()+5.
    def guard():
        require(time.monotonic() < end and exclusive() and not sdk.recovery_required,
                'timeout or ownership lost')
    def state(torque, goal, speed=None):
        guard()
        row = validate(read(sdk, exclusive), baseline,axis)
        guard()
        require(lo <= row['position'] <= hi and row['torque'] == torque
                and row['goal'] == goal and (speed is None or row['speed'] == speed),
                'camera state changed')
        return row
    def write(address, value):
        guard()
        sdk.write_word(axis, address, value, time.monotonic, min(end,time.monotonic()+.5))

    start = baseline[axis]['position']
    torque = baseline[axis]['torque']
    original = baseline[axis]['goal']
    require((drive_pan or axis==1 and 3 < abs(start-512) <= 44 or axis==5 and 623 <= start <= 630)
            and (original == start or (axis==1 and torque==0))
            and torque in (0,1) and not baseline[axis]['moving'], 'unexpected servo start or goal')
    row = state(torque,original)
    require(not row['moving'] and row['position'] == start, 'camera moved before command')
    if original != start:
        # An unpowered joint may have moved by hand. Never enable a stale goal.
        write(42,start)
        row=state(0,start)
        require(not row['moving'] and row['position']==start,'base did not stay still')
    write(46,50)
    row = state(torque,start,50)
    require(not row['moving'] and row['position'] == start, 'camera not still')
    if not torque:
        guard()
        require(sdk.packet.write1ByteTxRx(sdk.port,axis,40,1) == (0,0), 'torque unconfirmed')
        time.sleep(.15)
    row = state(1,start,50)
    require(not row['moving'] and abs(row['position']-start) <= 2, 'camera not held')
    direction = 1 if target>start else -1
    goal = start
    try:
        for _ in range(7):
            old = row['position']
            # Avoid leaving a tiny last step that may lie within the servo deadband.
            distance = (target-old)*direction
            require(distance>0, 'unexpected servo position')
            steps = (distance+9)//10
            goal = old+direction*((distance+steps-1)//steps)
            require(0 < (goal-old)*direction <= 10, 'unexpected direction')
            write(42,goal)
            deadline = time.monotonic()+1.
            while True:
                time.sleep(.06)
                row = state(1,goal,50)
                p = row['position']
                require(time.monotonic() < deadline and (goal-p)*direction>=-3 and (p-old)*direction>=-1,
                        'unexpected camera travel or timeout')
                if not row['moving'] and abs(p-goal) <= 3 and (p-old)*direction>0:
                    break
            print('TILT_STEP',goal,p,flush=True)
            if goal == target:
                return
        raise RuntimeError('step limit')
    except BaseException:
        if exclusive() and not sdk.recovery_required:
            print('TILT_HOLD',hold(sdk,axis,goal,authorize=lambda r:
                  exclusive() and lo <= r['position'] <= hi),flush=True)
        raise


def remote():
    import base64
    import cv2
    import fcntl
    import select
    import termios
    from agv import robotcfg
    from agv.hw import open_camera
    from agv.tools import drive_02
    from agv.tools.teach_shelf import read_bus, read_positions, capture
    from agv.task.servo_hold import hold_current_position
    drive_02.check_identity(True)
    require(sys.stdin.isatty() and Path('source.sha256').read_text()==ARCHIVE, 'installation changed')
    with Path('source.sha256').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        cam = open_camera('gst',robotcfg.resolve(robot='physical-2').cfg['camera'])
        try:
            def photo(label):
                for _ in range(6):
                    frame = cam.read()
                    require(frame is not None and frame.shape==(240,320,3), 'camera frame invalid')
                ok, jpg = cv2.imencode('.jpg',frame,[cv2.IMWRITE_JPEG_QUALITY,95])
                require(ok,'image unavailable')
                print(label+'_PIC',base64.b64encode(jpg.tobytes()).decode('ascii'),flush=True)
            with read_bus() as (sdk,exclusive):
                before = capture(sdk,exclusive)
                rows = read_positions(sdk,exclusive)
                v = validate(rows,rows,AXIS)
                print('TILT_BEFORE',before['degrees'],v,flush=True)
                photo('BEFORE')
                if DRIVE_PAN:
                    pose,missing=drive_02.measurements(drive_02.read_profile())
                    require(not missing and pose=={'1':-4.4,'5':24.8} and 510<=v['position']<=514
                            and abs(before['degrees']['5']-24.8)<=1.,'drive pose not verified')
                elif AXIS==1 and abs(v['position']-512)<=3:
                    print('TILT_CENTERED',v['position'],'no command',flush=True)
                    return
                require((AXIS==1 and abs(v['position']-512)<=44 or AXIS==5 and 623<=v['position']<=630)
                        and (v['goal']==v['position'] or AXIS==1 and v['torque']==0)
                        and not v['moving'], 'outside start window, no command')
                word,target=('491',491) if DRIVE_PAN else ('512',512) if AXIS==1 else ('20',606)
                termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
                print('TILT_CONFIRM',word,flush=True)
                end = time.monotonic()+120
                if not (select.select([sys.stdin],[],[],120)[0] and input().strip()==word
                        and time.monotonic()<end):
                    print('TILT_CANCEL no command',flush=True)
                    return
                adjust(sdk,exclusive,read_positions,hold_current_position,rows,True,AXIS,DRIVE_PAN)
                time.sleep(.35)
                after = capture(sdk,exclusive)
                v = validate(read_positions(sdk,exclusive),rows,AXIS)
                print('TILT_AFTER',after['degrees'],v,flush=True)
                photo('AFTER')
                require(v['torque']==1 and v['goal']==target and not v['moving']
                        and abs(v['position']-target)<=3 and abs(after['ticks'][str(AXIS)]-target)<=3,
                        'final position not verified')
                print('TILT_DONE',AXIS,after['degrees'][str(AXIS)],flush=True)
        finally:
            cam.close()


def launch():
    import ast, base64, re, shlex, socket, subprocess, zlib
    from . import probe
    from .drive_session import pairing
    from .renew_pair import receipt
    from .transit_setup import _directory
    from .active_station import active_folder
    from .post_view import save_photo
    require(sys.argv[1:] in ([],['--base-center'],['--drive-pan']), 'unknown option')
    drive_pan=sys.argv[1:]==['--drive-pan']
    axis = 1 if sys.argv[1:] else 5
    ticket,_,_ = pairing(probe.STATE)
    rec = receipt(_directory(ticket))
    require(not (active_folder(_directory(ticket))/'STOP').exists(),'emergency stop active')
    require(re.fullmatch('station-[A-Za-z0-9_-]{8}',rec['folder']) and
            re.fullmatch('[a-f0-9]{64}',rec['archive']), 'station not verified')
    source = Path(__file__).read_text(encoding='utf8').split('def launch():')[0]
    source += """
ARCHIVE=%r
AXIS=%d
DRIVE_PAN=%r
try:
    remote()
except BaseException as e:
    print('TILT_ERROR',type(e).__name__,str(e)[:150],flush=True)
    sys.exit(1)
""" % (rec['archive'],axis,drive_pan)
    ast.parse(source,feature_version=(3,6))
    body=base64.b64encode(zlib.compress(source.encode('utf8'))).decode('ascii')
    boot="import base64,zlib;exec(zlib.decompress(base64.b64decode('%s')))"%body
    cmd=('cd "$HOME/AGV-Integrated-02/transit-'+ticket+'/'+rec['folder']+'" && '
         'unset PYTHONPATH PYTHONHOME && exec python3 -Bu -c '+shlex.quote(boot))
    args=['ssh.exe','-tt','-e','none','-o','StrictHostKeyChecking=yes','-o','ForwardAgent=no',
          '-o','HostKeyAlgorithms=ssh-ed25519','-o','ConnectTimeout=25',probe.target(),cmd]
    folder=probe.STATE/(('pan491-' if drive_pan else 'base512-' if axis==1 else 'tilt20-')+str(time.time_ns()))
    folder.mkdir()
    with socket.socket() as guard, (folder/'result.txt').open('x',encoding='utf8') as log:
        if drive_pan:
            from urllib.request import build_opener, ProxyHandler
            import json
            with build_opener(ProxyHandler({})).open('http://127.0.0.1:8790/status',timeout=2) as res:
                state=json.load(res)
            require(state['phase']=='WAIT' and state['sent'] is False and state['robot']['link']=='OFFLINE'
                    and state['robot']['id']=='AGV_02','drive receiver must be inactive')
        else:
            guard.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            guard.bind(('127.0.0.1',8790))
        print('Jetbot 02 · 바퀴 정지 · '+('1번 받침만 주행 491로 정렬' if drive_pan else '1번 받침만 중앙 512로 정렬' if axis==1 else '5번 카메라만 20도 시험'),flush=True)
        with subprocess.Popen(args,stdout=subprocess.PIPE) as child:
            for raw in child.stdout:
                line=raw.decode('utf8','replace').strip()
                if line.startswith(('BEFORE_PIC ','AFTER_PIC ')):
                    label,data=line.split(' ',1)
                    (folder/label).mkdir()
                    save_photo(folder/label,'AGV_STOP_PHOTO '+data)
                elif line.startswith('TILT_'):
                    print(line,file=log,flush=True)
                    print(line.replace('TILT_','BASE_') if axis==1 else line,flush=True)
                    if line.startswith('TILT_CONFIRM'):
                        word='491' if drive_pan else '512' if axis==1 else '20'
                        print('정지·빈 차·팔 주변 확보·다른 제어 중지·즉시 전원 차단이 가능할 때만 '+word+' 입력 후 Enter (120초).\n'
                              +str(axis)+'번만 저속으로 맞추고 토크를 유지합니다. 취소는 빈 줄에서 Enter입니다.',flush=True)
            require(child.wait()==0, '결과 확인 필요 · 재시도하지 마세요.')


if __name__=='__main__':
    try:
        launch()
    except (OSError,ValueError,RuntimeError) as exc:
        print(str(exc))
        sys.exit(1)
