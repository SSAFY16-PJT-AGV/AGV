"""Open a one-shot supervised terminal and retain only the structured result."""
import argparse
import ast
import base64
import hashlib
import json
import re
import shlex
import subprocess
import time
import uuid
import zlib

from .probe import ROOT, STATE, target
from .post_view import remote_source, save_photo


BLUE_FROM = '157f3f4a617f449095efba27d24f68de'
# Exact, operator-confirmed trial 23. Any replacement or later attempt
# invalidates this one continuation, including an aborted login.
BLUE_RECORDS = {
    'arrival.json': '873d230ba1dbefadbc926dfb8473187f257ccddd0eaf91b180f0dd8830fd2092',
    'result.json': 'c3520bef8f04d92b6a0e3a5def2d86ead99fa82eed0189156e760ab0b34c9aad',
}


BLUE_CONTINUE='77ef405fbe475ad995a7daaf55364237'
BLUE_VIEW_BLOCKED='ab98b46ee3215ddb80653a060e278dba'
E10_STOP='30319c866cba538e83ab4ee177496821'
TURN_VIEW_STOP='20e7a14080305345889a32ba761cae33'
SIDE_STOP='87a11f34d5b45fa5b8aa34d38e666b88'
OBLIQUE_STOP='53a5050a141b5052889546d2b48ab836'
RED_VIEW='77946c633bf45b55a0807008d0b205f4'
RETURN_FROM='262a8fcfb372542bbc16d846063c5afa'
CENTER_FROM='e79fbfbf334d587d87cc10f8b08cf04f'
OFFSET_FROM='88d20d45552450dfb3ef8b198782e026'


def check_offset_origin():
    """Verify the latest 27B stop, its yellow crossing, and the operator's distance."""
    from .east_drive import crossing_speed
    from .trial_log import unique_fields
    trials=STATE/'trials'
    folder=max(trials.iterdir(),key=lambda f:f.stat().st_ctime_ns)
    if (folder.name!=OFFSET_FROM or folder.is_symlink() or not folder.is_dir()
            or folder.resolve()!=trials.resolve()/OFFSET_FROM or (folder/'arrival.json').exists()
            or (folder/'exit.txt').read_text(encoding='ascii').strip()!='0'):
        raise RuntimeError('가장 최근 시험이 27B 정차 기록이어야 합니다.')
    def read(name):
        path=folder/name
        if not path.is_file() or path.is_symlink() or path.stat().st_size>65536:
            raise RuntimeError('27B 정차 및 남은 거리 확인 기록이 필요합니다.')
        return json.loads(path.read_bytes(),object_pairs_hook=unique_fields)
    proof=read('confirmed.json')
    report=read('result.json')
    speed=read('speed.json')
    offset=read('offset.json')
    if (proof['trial_id']!=OFFSET_FROM or proof['robot']!='physical-2' or proof['target']!='N06'
            or proof['reached_confirmed'] is not False
            or not all(proof[k] is True for k in ('motion_detected','stop_commanded','stopped_confirmed'))
            or report['route_events']!=['N06'] or report['reason']!='speed observation unavailable'
            or report['return_motion'] is not True or report['stop_commanded'] is not True
            or report['yellow_exit'] is not False or report['offset_mm'] is not None):
        raise RuntimeError('27B 실물 정차 및 중앙 미도착 기록을 확인하세요.')
    measured=crossing_speed(report['return_trace'])
    if (not measured or measured['mm_s']!=36.42
            or speed!=dict(measured,robot='physical-2',trial_id=OFFSET_FROM,
                           source='post_run_yellow_edges',command_base=.3)):
        raise RuntimeError('27B 노란 패치 통과 속도를 재검증할 수 없습니다.')
    mm=offset.get('remaining_mm')
    if (offset.get('trial_id')!=OFFSET_FROM or offset.get('robot')!='physical-2'
            or offset.get('confirmed_by_operator') is not True
            or type(mm) is not int or mm not in (110,185)):
        raise RuntimeError('현장에서 확인한 N06 잔여 거리가 필요합니다.')
    return mm,measured['mm_s']


def check_center_origin():
    """Consume only the latest operator-confirmed 26B stop short of N06."""
    trials=STATE/'trials'
    recent=sorted(trials.iterdir(),key=lambda f:f.stat().st_ctime_ns)
    origin=recent[-1].name
    if origin=='0437946e1bc453208dce3595c4cee39b':
        failed=recent.pop()
        # TCP CloseWait before the very first camera check. No operator
        # prompt, telemetry, motion command or terminal session survived.
        if (failed.is_symlink() or {p.name for p in failed.iterdir()}!={'exit.txt'}
                or (failed/'exit.txt').read_text(encoding='ascii').strip()!='4294967295'):
            raise RuntimeError('27번 로그인 이전 연결 종료 상태를 확인하세요.')
    folder=recent[-1]
    if (folder.name!=CENTER_FROM or folder.is_symlink() or not folder.is_dir()
            or folder.resolve()!=trials.resolve()/CENTER_FROM or (folder/'arrival.json').exists()
            or (folder/'exit.txt').read_text(encoding='ascii').strip()!='0'):
        raise RuntimeError('가장 최근 시험이 26B 정차 기록인지 확인하세요.')
    records={}
    for name,digest in (
            ('confirmed.json','93a56cb8b0521aeffc92744dfc7295e799cc7673e516096d602b9df3a8e9a6c6'),
            ('result.json','ec93a1fc36afb0722db33ba2184e6bdc6ebdb4b725c855b5d739c9e60a9ec4bc')):
        path=folder/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
            raise RuntimeError('26B 정차 기록을 확인하세요.')
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:
            raise RuntimeError('26B 정차 기록이 변경됐습니다.')
        records[name]=json.loads(raw)
    proof,report=records['confirmed.json'],records['result.json']
    if (proof['trial_id']!=CENTER_FROM or proof['robot']!='physical-2' or proof['target']!='N06'
            or proof['reached_confirmed'] is not False or proof['motion_source']!='floor_camera'
            or not all(proof[k] is True for k in ('motion_detected','stop_commanded','stopped_confirmed'))
            or report['route_events']!=['N03','J07','J06','N06'] or report['yellow_exit'] is not False
            or report['return_motion'] is not True or report['stop_commanded'] is not True
            or report['reason']!='ambiguous eastbound stripe'):
        raise RuntimeError('26B의 노란 패치 접근 후 정차 확인이 필요합니다.')
    return origin


def check_return_origin():
    """Only the most recent, confirmed 25E alignment can start this trial."""
    trials=STATE/'trials'
    recent=sorted(trials.iterdir(),key=lambda f:f.stat().st_ctime_ns)
    origin=recent[-1].name
    if origin=='b12b6259712b5c6b8c1f4f57e0fe09ee':
        failed=recent.pop()
        if (failed.is_symlink() or {p.name for p in failed.iterdir()}!={'status.txt','exit.txt'}
                or (failed/'exit.txt').read_text().strip()!='1'
                or (failed/'status.txt').read_text(encoding='utf8').splitlines()!=[
                   'Camera pose, degrees 1=-4.9 5=24.8',
                   'N06 pass, camera line x=154.9. Vehicle stationary.',
                   'ONE approach to N06, 25 seconds maximum. Empty vehicle, no arm, no restart. Keep power cutoff ready.',
                   'Clear the route. Enter N06 only when ready. Other input cancels.',
                   'RuntimeError: confirmation mismatch']):
            raise RuntimeError('26번이 출발 전 취소됐는지 확인하세요.')
    folder=recent[-1]
    if (folder.name!=RETURN_FROM or folder.is_symlink() or not folder.is_dir()
            or folder.resolve()!=trials.resolve()/RETURN_FROM or (folder/'arrival.json').exists()
            or (folder/'exit.txt').read_text(encoding='ascii').strip()!='0'):
        raise RuntimeError('25E 정렬과 정차 확인이 가장 최근 기록이어야 합니다.')
    records={}
    for name,digest in (
            ('confirmed.json','2e96038dc92f8befbb8c393308fda6c80950d19da6a1a60aea0daf75cf071f26'),
            ('result.json','f2215f5ac182ab3f8de73c5af0f802ebe4bae91c81ee3e1aec5eb4d2da441113')):
        path=folder/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size>16384:
            raise RuntimeError('25E 정차 기록을 확인하세요.')
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:
            raise RuntimeError('25E 정차 기록이 변경됐습니다.')
        records[name]=json.loads(raw)
    proof,report=records['confirmed.json'],records['result.json']
    if (proof['trial_id']!=RETURN_FROM or proof['robot']!='physical-2' or proof['target']!='N06'
            or proof['reached_confirmed'] is not False or proof['motion_source']!='floor_camera'
            or not all(proof[k] is True for k in ('motion_detected','stop_commanded','stopped_confirmed'))
            or report['action']!='trim_right' or report['command_span_s']!=1.5163
            or report['final_alignment'] is not True or report['stop_commanded'] is not True):
        raise RuntimeError('25E 본선 정렬 후 정차 확인이 필요합니다.')
    return origin


def check_red_trim():
    folder=max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
    if folder.name!=RED_VIEW or folder.is_symlink():
        raise RuntimeError('25D 이후 위치를 다시 확인하세요.')
    data=json.loads((folder/'confirmed.json').read_bytes())
    report=json.loads((folder/'result.json').read_bytes())
    if (data['trial_id']!=RED_VIEW or data['robot']!='physical-2' or data['target']!='N06'
            or not all(data[k] is True for k in ('stopped_confirmed','motion_detected','stop_commanded'))
            or data['reached_confirmed'] is not False or report['action']!='turn_left'
            or report['command_span_s']!=5.4837 or report['stop_commanded'] is not True
            or report['final_alignment'] is not True or report['pivot_command']!=[-.22,.22]):
        raise RuntimeError('25D 좌회전 정차 확인 필요')
    return RED_VIEW


def check_oblique_stop():
    folder=max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
    if folder.name!=OBLIQUE_STOP or folder.is_symlink():
        raise RuntimeError('25C 이후 위치를 확인하세요.')
    d=json.loads((folder/'confirmed.json').read_bytes())
    if (d['trial_id']!=folder.name or d['robot']!='physical-2' or d['target']!='N06'
            or d['motion_source']!='operator' or d['motion_detected'] is not True
            or d['stopped_confirmed'] is not True or d['reached_confirmed'] is not False
            or not (folder/'reboot.jpg').is_file() or (folder/'exit.txt').read_text().strip()!='255'
            or not d['reason'].startswith('현장 확인으로 약 45도 추가 좌회전')):
        raise RuntimeError('25C 재부팅 후 정지 확인 필요')
    return OBLIQUE_STOP


def check_side_stop():
    folder=max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
    if folder.name!=SIDE_STOP or folder.is_symlink():
        raise RuntimeError('25B 이후 위치를 다시 확인하세요.')
    status=json.loads((folder/'confirmed.json').read_bytes())
    report=json.loads((folder/'result.json').read_bytes())
    if (status['trial_id']!=SIDE_STOP or status['robot']!='physical-2' or status['target']!='N06'
            or status['reached_confirmed'] is not False or (folder/'arrival.json').exists()
            or not all(status[k] is True for k in ('motion_detected','stop_commanded','stopped_confirmed'))
            or not status['reason'].startswith('현장 확인으로 약 90도 좌회전 후 정차')
            or report['action']!='turn_left' or report['reason']!='local timeout'
            or report['stop_commanded'] is not True or report['empty_seen'] is not False
            or report['frames']!=199 or report['turn_motion'] is not True
            or (folder/'exit.txt').read_text().strip()!='0'):
        raise RuntimeError('25B 90도 정차 확인 필요')
    return SIDE_STOP


def check_turn_origin():
    recent=sorted((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
    origin=recent[-1].name
    if origin==TURN_VIEW_STOP:
        failed=recent.pop()
        if (failed.is_symlink() or {p.name for p in failed.iterdir()}!={'status.txt','exit.txt','last.jpg'}
                or (failed/'exit.txt').read_text().strip()!='1'
                or (failed/'status.txt').read_text(encoding='utf8').splitlines()!=[
                     'Camera pose, degrees 1=-4.4 5=24.8','RuntimeError: not the stopped E10 blue view']):
            raise RuntimeError('25번 출발 전 취소 기록을 확인하세요.')
    folder=recent[-1]
    if folder.name!=E10_STOP or folder.is_symlink():
        raise RuntimeError('24B 정지 이후의 상태를 확인하세요.')
    status=json.loads((folder/'confirmed.json').read_bytes())
    report=json.loads((folder/'result.json').read_bytes())
    if (status['trial_id']!=E10_STOP or status['robot']!='physical-2' or status['target']!='N02'
            or status['reached_confirmed'] is not False or (folder/'arrival.json').exists()
            or not all(status[k] is True for k in ('motion_detected','stop_commanded','stopped_confirmed'))
            or report['route']!=['N03','N02'] or report['reason']!='unbalanced blue patch'
            or report['stop_commanded'] is not True or report['blue_exit'] is not False
            or report['blue_top']!=209 or report['curve_y']!=138 or report['blue_seen'] is not True
            or (folder/'exit.txt').read_text().strip()!='0'):
        raise RuntimeError('24B 정차 및 미도착 기록이 일치하지 않습니다.')
    return origin


def check_blue_origin(resuming=False):
    trials = STATE/'trials'
    source = trials/BLUE_FROM
    recent=sorted(trials.iterdir(),key=lambda f:f.stat().st_ctime_ns)
    if resuming:
        if recent[-1].name==BLUE_VIEW_BLOCKED:
            failed=recent.pop()
            if (failed.is_symlink() or {p.name for p in failed.iterdir()}!={'status.txt','exit.txt','last.jpg'}
                    or (failed/'exit.txt').read_text().strip()!='1'
                    or (failed/'status.txt').read_text(encoding='utf8').splitlines()!=[
                         'Camera pose, degrees 1=-4.4 5=24.8','RuntimeError: unclear right bend']):
                raise RuntimeError('24B가 출발 전에 취소된 시험인지 확인하세요.')
        previous=recent.pop()
        if previous.name!=BLUE_CONTINUE or previous.is_symlink():
            raise RuntimeError('24번 현장 정지 기록을 확인하세요.')
        proof=json.loads((previous/'confirmed.json').read_bytes())
        observation=json.loads((previous/'result.json').read_bytes())
        if (proof['target']!='N02' or proof['trial_id']!=previous.name or proof['robot']!='physical-2'
                or proof['stopped_confirmed'] is not True or proof['reached_confirmed'] is not False
                or proof['motion_detected'] is not True or observation['stop_commanded'] is not True
                or observation['reason']!='unexpected colour before N02'
                or observation['blue_exit'] is not False or observation['blue_top']!=118
                or observation['curve_y']!=91 or observation['blue_seen'] is not True):
            raise RuntimeError('24번 측정과 정지 위치가 일치하지 않습니다.')
    if (not source.is_dir() or source.is_symlink() or source.resolve() != trials.resolve()/BLUE_FROM
            or recent[-1]!=source):
        raise RuntimeError('23번 N03 정차가 마지막 시험이어야 합니다.')
    records = {}
    for name, expected in BLUE_RECORDS.items():
        path = source/name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 16384:
            raise RuntimeError('23번 정차 증거 파일을 확인하세요.')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise RuntimeError('23번 정차 증거가 변경됐습니다.')
        records[name] = json.loads(raw)
    arrival, report = records['arrival.json'], records['result.json']
    if (arrival.get('trial_id') != BLUE_FROM or arrival.get('robot') != 'physical-2'
            or arrival.get('target') != 'N03' or arrival.get('motion_source') != 'floor_camera'
            or not all(arrival.get(k) is True for k in
                       ('motion_detected', 'stop_commanded', 'stopped_confirmed', 'reached_confirmed'))
            or report.get('reason') != 'N03_blue_reference_stop' or report.get('blue_edge') != 185.
            or not all(report.get(k) is True for k in
                       ('red_exit', 'red_motion', 'motion_detected', 'stop_commanded'))):
        raise RuntimeError('23번 N03 도착과 파란 변 확인 기록이 일치하지 않습니다.')


def command(enable, retry=False, visual=False, edge=False, center=False, route03=False, resume03=False,
            align03=False, blue02=False,continue_blue=False,pivot=False,remainder=False,final=False,trim=False,
            return_n06=False,center_return=False,yellow_offset=False):
    if yellow_offset and center_return:
        raise ValueError('한 가지 시험만 선택하세요.')
    return_n06=return_n06 or center_return or yellow_offset
    if trim and (not pivot or remainder or final):
        raise ValueError('only right trim allowed')
    if final and not remainder:
        raise ValueError('oblique turn required')
    if remainder and not pivot:
        raise ValueError('turn required')
    if sum((retry,visual,edge,center,route03,resume03,align03,blue02,pivot,return_n06)) > 1:
        raise ValueError('한 가지 시험만 선택하세요.')
    if return_n06:
        if enable is not True or continue_blue:
            raise ValueError('N06 복귀는 --enable-motors 단독 시험만 허용합니다.')
        if yellow_offset:
            offset=check_offset_origin()
        else:
            check_center_origin() if center_return else check_return_origin()
    if pivot:
        if enable is not True or continue_blue:
            raise ValueError('Only an explicitly enabled E10 turn is allowed')
        check_red_trim() if trim else check_oblique_stop() if final else check_side_stop() if remainder else check_turn_origin()
    if blue02:
        if enable is not True:
            raise ValueError('N02 시험에는 --enable-motors가 필요합니다.')
        check_blue_origin(continue_blue)
    report = json.loads((STATE/'release.json').read_bytes())
    verified = json.loads((STATE/'calibration.json').read_bytes())
    name = report['path']
    if (not re.fullmatch(r'[a-f0-9]{7,40}-[a-zA-Z0-9_-]{8}',name)
            or report['robot'] != 'physical-2' or not report['drive']['ok']
            or verified['robot'] != 'physical-2' or verified['verified'] is not True
            or verified['release'] != name):
        raise RuntimeError('확인된 2번 기체 배포본이 없습니다.')
    source = ((ROOT/'agv/patch_exit.py').read_bytes()+b'\n'+
              remote_source().encode('utf8')+b'\n'+(ROOT/'field02/approach.py').read_bytes())
    if route03 or resume03:
        addon=(ROOT/'field02/mainline.py').read_bytes()
        if resume03:
            addon+=b'\n'+(ROOT/'field02/resume03.py').read_bytes()
        source = source.replace(b'from agv import arm, robotcfg',
                   addon+b'\nfrom agv import arm, robotcfg',1)
    if align03 or blue02:
        extra = 'field02/blue02.py' if blue02 else 'field02/align03.py'
        source=source.replace(b'from agv import arm, robotcfg',
            (ROOT/extra).read_bytes()+b'\nfrom agv import arm, robotcfg',1)
    if return_n06:
        from .trial_display import remote_frames
        addon=(remote_frames('return').encode('ascii')+b'\n'+
               (ROOT/'field02/east_plan.py').read_bytes()+b'\n'+
               (ROOT/'field02/east_drive.py').read_bytes())
        source=source.replace(b'from agv import arm, robotcfg',
                              addon+b'\nfrom agv import arm, robotcfg',1)
    if edge or center or route03 or resume03 or align03 or blue02 or return_n06:
        source = (ROOT/'field02/floor_motion.py').read_bytes()+b'\n'+source
    if center_return:
        source=b'CENTER_RETURN=True\n'+source
    if yellow_offset:
        # Dry-run the server's two planned envelopes over this pinned SSH
        # connection. No MQTT publication, route mutation or motor output.
        from server.charge_trip import plan_trip, MAP
        from agv.link.orders import OrderBook
        orders=plan_trip(uuid.uuid4().hex[:16],'N06','E7~r',['N03','N02'])
        book=OrderBook(MAP)
        samples=[]
        for i in (1,2):
            payload=json.dumps(orders[i],separators=(',',':'))
            d=book.check(payload)
            samples.append((payload,d.digest))
            book.commit(d)
        probe="""from agv.link.orders import OrderBook
_preview=OrderBook('mat_ssafy_v3@v0')
for _payload,_digest in %r:
    _decision=_preview.check(_payload)
    if _decision.digest!=_digest or _decision.order['action_at_end']!={'type':'none'}:
        raise RuntimeError('route preview mismatch')
    _preview.commit(_decision)
del _preview
print('Order preview OK: N03, N02. SSH dry run only. No dispatch.',flush=True)
"""%samples
        source=(('YELLOW_OFFSET=%r\n'%(offset,))+probe).encode('ascii')+source
    if blue02:
        from .trial_display import remote_frames
        source=('N02_RESUME=%r\n'%continue_blue+remote_frames()).encode('ascii')+b'\n'+source
    if pivot:
        source=('TURN_REMAINDER=%r\nTURN_FINAL=%r\nTURN_TRIM=%r\n'%(remainder,final,trim)).encode('ascii')+(ROOT/'field02/turn02.py').read_bytes()+b'\n'+source
    ast.parse(source,feature_version=(3,6))
    b64 = base64.b64encode(zlib.compress(source)).decode('ascii')
    bootstrap = ("import base64,zlib; exec(compile(zlib.decompress(base64.b64decode('%s')), "
                 "'approach.py','exec'))" % b64)
    remote = ('cd "$HOME/AGV-Integrated-02/'+name+'" && '
              'test "$(cat agv/config/robot_id)" = physical-2 && '
              'test "${AGV_ROBOT_ID:-physical-2}" = physical-2 && '
              'unset PYTHONPATH PYTHONHOME && export PYTHONIOENCODING=utf8 && '
              'exec python3 -Bu -c '+shlex.quote(bootstrap))
    if enable:
        remote += ' --enable-motors'
        if retry:
            remote += ' --n06-short'
        if visual:
            remote += ' --n06-visual'
        if edge:
            remote += ' --n06-edge'
        if center:
            remote += ' --n06-center'
        if route03:
            remote += ' --route-n03'
        if resume03:
            remote += ' --continue-n03'
        if align03:
            remote += ' --align-n03'
        if blue02:
            remote += ' --blue-n02'
        if pivot:
            remote += ' --turn-e10'
        if return_n06:
            remote += ' --return-n06'
    return ['ssh.exe','-tt','-e','none','-o','StrictHostKeyChecking=yes',
            '-o','ForwardAgent=no','-o','HostKeyAlgorithms=ssh-ed25519',
            '-o','ConnectTimeout=25','-o','ServerAliveInterval=10',
            '-o','ServerAliveCountMax=3',target(),remote]


def save_result(folder, report, destination='N06'):
    if (type(report['motion_detected']) is not bool or report['stop_commanded'] is not True
            or not isinstance(report['reason'],str)):
        raise RuntimeError('주행 결과 형식 오류')
    stamp=time.time()
    record=dict(robot='physical-2',trial_id=folder.name,target=destination,
                motion_detected=report['motion_detected'],motion_source='floor_camera',
                motion_confirmed_at=stamp if report['motion_detected'] else None,
                stop_commanded=True,stopped_confirmed=False,reached_confirmed=False,
                reason=report['reason'])
    (folder/'result.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    (folder/'evidence.json').write_text(json.dumps(record,indent=2),encoding='utf8')


def main():
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--enable-motors', action='store_true')
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument('--n06-short', action='store_true')
    modes.add_argument('--n06-visual', action='store_true')
    modes.add_argument('--n06-edge', action='store_true')
    modes.add_argument('--n06-center', action='store_true')
    modes.add_argument('--route-n03',action='store_true')
    modes.add_argument('--continue-n03',action='store_true')
    modes.add_argument('--align-n03',action='store_true')
    modes.add_argument('--blue-n02',action='store_true')
    modes.add_argument('--continue-blue',action='store_true')
    modes.add_argument('--turn-e10',action='store_true')
    modes.add_argument('--finish-turn',action='store_true')
    modes.add_argument('--align-east',action='store_true')
    modes.add_argument('--trim-right',action='store_true')
    modes.add_argument('--return-n06',action='store_true')
    modes.add_argument('--center-return',action='store_true')
    modes.add_argument('--yellow-offset',action='store_true')
    args=parser.parse_args()
    args.return_n06 |= args.center_return or args.yellow_offset
    args.blue_n02 |= args.continue_blue
    args.finish_turn |= args.align_east
    args.turn_e10 |= args.finish_turn or args.trim_right
    if args.blue_n02 and not args.enable_motors:
        parser.error('--blue-n02 requires --enable-motors')
    if args.return_n06 and not args.enable_motors:
        parser.error('--return-n06 requires --enable-motors')
    to_red=args.route_n03 or args.continue_n03 or args.align_n03
    if args.align_n03:
        source=max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
        report=json.loads((source/'result.json').read_bytes())
        verified=json.loads((source/'confirmed.json').read_bytes())
        if (source.name!='716979ab037a477a9604e2c2e3b33daf'
                or verified.get('trial_id')!=source.name or verified.get('target')!='N03'
                or verified.get('robot')!='physical-2' or verified.get('reached_confirmed') is not False
                or not all(verified.get(k) is True for k in ('motion_detected','stopped_confirmed','stop_commanded'))
                or report.get('last_node')!='N03' or report.get('red_exit') is not False
                or report.get('route_events')!=['merge','patch','tee'] or report.get('stop_commanded') is not True):
            raise RuntimeError('22번 정차 기록이 일치하지 않습니다.')
    if args.continue_n03:
        source=max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
        report=json.loads((source/'result.json').read_bytes())
        verified=json.loads((source/'confirmed.json').read_bytes())
        if (source.name!='07e89dc75f984518b3ea6448bfa854d4'
                or verified.get('trial_id')!=source.name or verified.get('target')!='N03'
                or verified.get('robot')!='physical-2' or verified.get('reached_confirmed') is not False
                or not all(verified.get(k) is True for k in ('motion_detected','stopped_confirmed','stop_commanded'))
                or report.get('reason')!='mainline distance limit' or report.get('red_exit') is not False
                or report.get('last_node')!='J06' or report.get('route_events')!=['split']
                or report.get('route')!=['N06','J06','J07','N03'] or report.get('stop_commanded') is not True):
            raise RuntimeError('21번 주행과 중간 정지 기록이 일치하지 않습니다.')
    if args.route_n03:
        source=max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
        verified=json.loads((source/'arrival.json').read_bytes())
        if (verified.get('target')!='N06' or verified.get('trial_id')!=source.name
                or verified.get('robot')!='physical-2' or not all(verified.get(k) is True
                for k in ('motion_detected','stopped_confirmed','reached_confirmed','stop_commanded'))):
            raise RuntimeError('N06 현장 도착 확인이 필요합니다.')
    if args.n06_edge or args.n06_center:
        source = max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)
        # A documented pre-login cancellation cannot supersede motion or a drive prompt.
        if ({p.name for p in source.iterdir()} == {'exit.txt','login_cancelled.json'}
                and (source/'exit.txt').read_text(encoding='ascii').strip() != '0'):
            prior=json.loads((source/'login_cancelled.json').read_bytes())['previous_trial']
            previous=sorted(source.parent.iterdir(),key=lambda f:f.stat().st_ctime_ns)[-2]
            if not re.fullmatch('[0-9a-f]{32}',prior) or previous.name!=prior:
                raise RuntimeError('직전 현장 시험을 확인하세요.')
            source=previous
        last = json.loads((source/'result.json').read_bytes())
        verified = json.loads((source/'confirmed.json').read_bytes())
        if (args.n06_center and last.get('reason') == 'unclear mainline after patch'
                and last.get('offset_goal_mm') == 110 and last.get('stop_commanded') is True
                and last.get('motion_detected') is False and verified.get('trial_id') == source.name
                and verified.get('robot') == 'physical-2' and verified.get('target') == 'N06'
                and verified.get('stopped_confirmed') is True and verified.get('motion_detected') is False
                and verified.get('reached_confirmed') is False
                and verified.get('reason','').startswith('현장 확인 결과 실제 이동 없음')):
            # Allow only a single explicitly supervised recheck of the same starting pose.
            source=sorted(source.parent.iterdir(),key=lambda f:f.stat().st_ctime_ns)[-2]
            last=json.loads((source/'result.json').read_bytes())
            verified=json.loads((source/'confirmed.json').read_bytes())
        if (verified.get('trial_id') != source.name or verified.get('robot') != 'physical-2'
                or verified.get('target') != 'N06' or verified.get('reached_confirmed') is not False
                or verified.get('stopped_confirmed') is not True or verified.get('motion_detected') is not True
                or last.get('stop_commanded') is not True):
            raise RuntimeError('N06 접근과 현장 정차를 확인한 기록이 필요합니다.')
        if args.n06_center:
            at_half = last.get('reason') == 'offset_limit' and last.get('offset_goal_mm') == 75
            partial = (last.get('reason') == 'unclear mainline after patch'
                       and last.get('offset_goal_mm') == 110 and 0 < last.get('offset_elapsed',1) < .35
                       and verified.get('reason','').startswith('현장 확인으로 소폭 이동 후 정차'))
            if (not (at_half or partial)
                    or verified.get('motion_source') != 'operator'
                    or not 0 <= time.time()-verified['motion_confirmed_at'] < 900):
                raise RuntimeError('19번 직후의 현장 위치를 확인하세요.')
        elif last.get('reason') != 'yellow_exit' or last.get('motion_detected') is not True:
            raise RuntimeError('N06 입구에서 정차한 직전 시험이 필요합니다.')
    if args.yellow_offset:
        offset=check_offset_origin()
    command_line=command(args.enable_motors,args.n06_short,args.n06_visual,args.n06_edge,args.n06_center,
                         args.route_n03,args.continue_n03,args.align_n03,blue02=args.blue_n02,continue_blue=args.continue_blue,
                         pivot=args.turn_e10,remainder=args.finish_turn,final=args.align_east,trim=args.trim_right,
                         return_n06=args.return_n06,center_return=args.center_return,yellow_offset=args.yellow_offset)
    # A deterministic reservation prevents concurrent terminals from both
    # consuming the same operator-confirmed N03 stop.
    run_id = uuid.uuid5(uuid.UUID(BLUE_FROM), 'blue-n02') if args.blue_n02 else uuid.uuid4()
    if args.continue_blue:
        # A single new operator-confirmed attempt is possible after the
        # documented preflight rejection. The camera must pass both checks.
        origin=BLUE_VIEW_BLOCKED if (STATE/'trials'/BLUE_VIEW_BLOCKED).is_dir() else BLUE_CONTINUE
        run_id=uuid.uuid5(uuid.UUID(origin),'continue-blue')
    if args.turn_e10:
        origin=check_red_trim() if args.trim_right else check_oblique_stop() if args.align_east else check_side_stop() if args.finish_turn else check_turn_origin()
        run_id=uuid.uuid5(uuid.UUID(origin),'turn-e10')
    if args.yellow_offset:
        if check_offset_origin()!=offset:
            raise RuntimeError('N06 잔여 거리 확인 기록이 변경됐습니다.')
        run_id=uuid.uuid5(uuid.UUID(OFFSET_FROM),'yellow-offset')
    elif args.center_return:
        run_id=uuid.uuid5(uuid.UUID(check_center_origin()),'center-return')
    elif args.return_n06:
        run_id=uuid.uuid5(uuid.UUID(check_return_origin()),'return-n06')
    folder=STATE/'trials'/run_id.hex
    folder.mkdir(parents=True)
    if args.yellow_offset:
        print('28번 · 노란 N06 잔여 거리 %dmm 접근 1회. 최대 5.4초, 팔 동작과 자동 재출발 없음.'%offset[0],flush=True)
        print('남은 거리와 빈 차, 배터리 선, 전방 경로, 즉시 전원 차단 준비를 확인한 뒤 N06 또는 n06을 입력하세요.',flush=True)
    elif args.center_return:
        print('27번 · 현재 정차 위치에서 노란 N06 중앙 접근 1회. 최대 12초, 팔 동작과 자동 재출발 없음.',flush=True)
        print('빈 차, 배터리 선과 전방 경로, 즉시 전원 차단 준비를 확인한 뒤 N06 또는 n06을 입력하세요.',flush=True)
    elif args.return_n06:
        print('26번 · 빨간 N03 방향 본선을 따라 노란 N06으로 1회 복귀합니다. 최대 25초, 팔 동작과 자동 재출발 없음.',flush=True)
        print('후방 초음파로 전방을 제동하지 않습니다. 빈 차와 전방 전체 경로, 즉시 전원 차단 준비를 확인한 뒤 N06을 입력하세요.',flush=True)
    elif args.turn_e10:
        print(('25E번 · 우측 정렬 1회, 최대 3.2초.' if args.trim_right else '25D번 · 좌회전 정렬 1회, 최대 5.5초.' if args.align_east else '25번 · 제자리 좌회전 1회, 최대 8초.')+' 전진·팔 동작·자동제동 없음.',flush=True)
        print('현재 위치에서 차체와 팔의 회전 반경 전체가 비고 즉시 전원을 끌 수 있을 때만 TURN 입력.',flush=True)
    elif args.blue_n02:
        print(('24B번 · 현재 자리에서' if args.continue_blue else '24번 · N03에서')+' 파란 N02까지 직진 1회. 최대 8.5초, 회전·팔 동작·자동 재출발 없음.',flush=True)
        print('초음파는 후방입니다. 빈 차와 전방 경로, 전원 차단 준비를 직접 확인한 후에만 N02 입력.',flush=True)
    elif args.align_n03:
        print('23번 · N03 중앙 정차. 빨강 이탈과 파란 N02 앞쪽 변을 추적합니다. 최대 5.5초.',flush=True)
        print('초음파는 후방입니다. 전방을 직접 확인하고 바로 전원을 끌 수 있을 때만 N03 입력.',flush=True)
    elif args.continue_n03:
        print('22번 · 팀 지도 E8 → J07 → N03. 빨간색 접근 확인 전 6.5초, 전체 최대 9.5초.',flush=True)
        print('빈 차·경로·현장 전원 차단 준비 후에만 N03 입력. 초음파 자동제동 없음. 팔 동작 없음.',flush=True)
    elif args.route_n03:
        print('21번 · N06 → J06 → J07 → N03 본선 1회. 최대 6.5초, 회전·팔 동작 없음.',flush=True)
        print('경로와 전원 차단 준비 후 Clear the route 문구에서 N03을 입력하세요.',flush=True)
    elif args.enable_motors:
        print('Jetson 2 · N06 접근 후 정지. 회전·팔·자동 재시작 없음.',flush=True)
        if args.n06_short:
            print('17번 · 노란 패치 앞에서 최대 1.2초만 본선 추종 후 정지합니다.',flush=True)
        if args.n06_visual:
            print('18번 · 본선에서 목표색 하단 이탈 시 정지. 접근이 확인될 때만 최대 2.45초.',flush=True)
        if args.n06_edge:
            print('19번 · N06 시작 변에서 75mm 추정 전진만 시험합니다. 상한 0.60초.',flush=True)
        if args.n06_center:
            print('20번 · 앞끝이 노란색 절반 부근일 때만 진행하세요. 추정 110mm 전진, 최대 0.90초.',flush=True)
        print('빈 차와 경로를 확인하고 전원 차단 준비 후, Clear the route 안내가 뜨면 N06만 입력하세요. 다른 입력은 취소입니다.',flush=True)
    else:
        print('정지 검사만 진행합니다.',flush=True)
    result=None
    if args.blue_n02 or args.return_n06:
        from .trial_display import CameraFeed
        feed=CameraFeed(folder,'return') if args.return_n06 else CameraFeed(folder)
    with subprocess.Popen(command_line,stdout=subprocess.PIPE) as ssh:
        for raw in ssh.stdout:
            line=raw.decode('utf8','replace').strip()
            if line.startswith('AGV_FRAME ') and (args.blue_n02 or args.return_n06):
                feed.receive(line)
            elif line.startswith('AGV_TRIAL '):
                result=json.loads(line[len('AGV_TRIAL '):])
                save_result(folder,result,'N02' if args.blue_n02 else 'N03' if to_red else 'N06')
                if args.n06_short or args.n06_visual or args.n06_edge or args.n06_center or to_red or args.blue_n02 or args.turn_e10 or args.return_n06:
                    from .trial_log import read_evidence, record
                    try:
                        print('관제 기록 추가', len(record(read_evidence(folder/'evidence.json'))),flush=True)
                    except Exception as exc:
                        print('관제 기록 보류',exc,flush=True)
            elif line.startswith('AGV_STOP_PHOTO ') and (result is not None or to_red or args.blue_n02 or args.turn_e10 or args.return_n06):
                print('마지막 바닥 영상' if result is not None else '출발 전 영상',save_photo(folder,line),flush=True)
            elif line.startswith(('Order preview OK','Camera pose','N06 pass','N03 pass','N02 pass','TURN pass','ONE pivot','ONE approach','Clear the route','STOP issued.',
                                  'RuntimeError:', 'ValueError:', 'ImportError:', 'OSError:', 'PermissionError:',
                                  'ModuleNotFoundError:', 'KeyboardInterrupt', 'cv2.error:')):
                print(line,flush=True)
                with (folder/'status.txt').open('a',encoding='utf8') as fp:
                    print(line,file=fp)
        code=ssh.wait()
    (folder/'exit.txt').write_text(str(code),encoding='ascii')
    if result is not None:
        print('바닥 영상의 이동 변화 감지',result['motion_detected'],flush=True)
    if code or (args.enable_motors and result is None):
        print('결과 미확인 또는 취소. 현장에서 정지 확인 후 재실행하지 마세요.',flush=True)
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
