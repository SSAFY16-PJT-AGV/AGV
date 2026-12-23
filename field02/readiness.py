"""Read-only local inventory. No live checks or permission to start a vehicle."""
import hashlib
import io
import ipaddress
import json
import math
from pathlib import Path
import re

from dotenv.parser import parse_stream


ROOT = Path(__file__).resolve().parents[1]
SLOTS = ('01', '02')
TARGETS = ('JETSON_01_SSH_TARGET', 'JETSON_02_SSH_TARGET', 'PI_SSH_TARGET')
FIELDS = TARGETS + ('AGV_JETSON_01', 'AGV_JETSON_02')


def _read(path):
    if (not path.is_symlink() and path.is_file() and path.resolve(strict=True) == path
            and path.stat().st_size <= 262144):
        return path.read_text(encoding='utf-8-sig')
    return ''


def _record(path):
    try:
        value = json.loads(_read(path))
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError, RuntimeError):
        return {}


def _settings():
    # Parse literal assignments only. Do not consult the process environment,
    # interpolate secrets, log malformed lines or silently override duplicates.
    values = {}
    try:
        for item in parse_stream(io.StringIO(_read(ROOT/'.env.pi'))):
            if item.error:
                return {}
            if item.key in FIELDS:
                if item.key in values:
                    return {}
                values[item.key] = item.value or ''
    except (ValueError, OSError, RuntimeError):
        return {}
    return values


def _host(target):
    if not re.fullmatch('[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]{0,252}', target):
        return ''
    host = target.split('@')[1].lower()
    if host.endswith('.'):
        host = host[:-1]
    if re.fullmatch('[0-9.]+', host):
        try:
            address = ipaddress.IPv4Address(host)
            return '' if address.is_loopback or address.is_unspecified or address.is_multicast else host
        except ValueError:
            return ''
    label = '[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    return host if host != 'localhost' and all(re.fullmatch(label, x) for x in host.split('.')) else ''


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _calibration(robot):
    config = ROOT/'agv/config/robots'/robot
    lens = _record(config/'camera_calib.json')
    matrix, distortion = lens.get('K'), lens.get('D')
    sizes = [lens.get(k) for k in ('capture_size', 'runtime_size')]
    camera = (isinstance(lens.get('model'), str) and bool(lens['model'])
              and isinstance(matrix, list) and len(matrix) == 3
              and all(isinstance(row, list) and len(row) == 3 and all(map(_number, row)) for row in matrix)
              and isinstance(distortion, list) and len(distortion) >= 4 and all(map(_number, distortion))
              and all(isinstance(s, list) and len(s) == 2 and all(type(v) is int and v > 0 for v in s)
                      for s in sizes))
    profile = _record(config/'explore.json')
    try:
        arm = profile['arm']
        pose = arm.get('drive_measured_deg', arm.get('servo_angles'))
        distances = [profile['geom'][k] for k in ('ctrl_ahead_mm', 'patch_ahead_mm')]
        scales = [profile.get('patch', {}).get('length_mm'), profile['robot'].get('speed_mm_s')]
        drive = (profile['robot'].get('id') == robot
                 and all(_number(d) and d > 0 for d in distances)
                 and any(_number(d) and d > 0 for d in scales)
                 and all(_number(pose.get(axis)) for axis in ('1', '5')))
    except (AttributeError, KeyError, TypeError):
        drive = False
    return camera, drive


def _records(slot, robot, target):
    session = receiver = pending = False
    if not target:
        return session, receiver, pending
    digest = hashlib.sha256(target.encode('ascii')).hexdigest()
    try:
        state = ROOT/'.field'/slot
        if state.resolve() != state:
            return False, False, False
        for folder in state.glob('transit-*'):
            if not re.fullmatch('transit-[a-f0-9]{32}', folder.name) or folder.resolve() != folder:
                continue
            cfg = _record(folder/'session/session.json')
            meta = _record(folder/'setup.json')
            if (cfg.get('slot') != slot or cfg.get('robot_id') != robot
                    or meta.get('ticket') != folder.name[8:] or meta.get('target_sha') != digest):
                continue
            session = True
            verified = _record(folder/'west-receiver.json')
            ack = verified.get('ack')
            if ack == [1, 1] and all(type(i) is int for i in ack) and verified.get('motion') is False:
                receiver = True
            elif not verified:
                transfer = _record(folder/'west-pending.json')
                pending |= (transfer.get('ticket') == meta['ticket'] and transfer.get('pending') is True
                            and transfer.get('motion') is False and 'ack' not in transfer)
    except (OSError, RuntimeError):
        return False, False, False
    return session, receiver, pending


def summary():
    """Return only fixed labels and booleans, even when configuration is invalid."""
    values = _settings()
    hosts = [_host(values.get(key, '')) for key in TARGETS]
    identities = [values.get('AGV_JETSON_01', 'physical-1'), values.get('AGV_JETSON_02', '')]
    rows = []
    for i, slot in enumerate(SLOTS):
        robot = 'physical-'+slot[-1]
        present = bool(hosts[i])
        distinct = present and hosts.count(hosts[i]) == 1
        explicit = 'AGV_JETSON_'+slot in values
        identity = identities[i] == robot and identities.count(robot) == 1
        registered = distinct and identity
        camera, drive = _calibration(robot)
        session, receiver, pending = _records(slot, robot, values[TARGETS[i]] if registered else '')
        notes = []
        if not present:
            notes.append('장비 등록에서 Jetson 계정과 주소를 확인하세요.')
        elif not distinct:
            notes.append('두 Jetson과 Pi에 서로 다른 장비 주소를 등록하세요.')
        if not identity:
            notes.append('기체 번호와 물리 ID가 일치하고 중복되지 않는지 확인하세요.')
        elif not explicit:
            notes.append('1호기 기본 물리 ID를 적용했습니다.')
        if not camera:
            notes.append('기체 전용 카메라 렌즈 보정 기록이 필요합니다.')
        if not drive:
            notes.append('카메라 자세와 조향선·패치 거리 등 기체별 주행 실측 기록이 필요합니다.')
        if not session:
            notes.append('등록 대상과 일치하는 전용 장비 세션 기록이 없습니다.')
        if pending:
            notes.append('전송 후 실제 MQTT 구독 확인이 필요한 기록이 있습니다.')
        elif session and not receiver:
            notes.append('서향 주행 수신기의 구독 확인 기록이 없습니다.')
        if slot == '01':
            notes.append('1호기는 관측을 지원합니다. 전용 서향 주행과 웹 이동 명령은 아직 지원하지 않습니다.')
        else:
            notes.append('인증서 유효성, 실시간 연결, 정차 상태는 별도 확인이 필요합니다.')
        rows.append(dict(slot=slot, registered=registered, target_present=present, distinct=distinct,
                         identity_ok=identity, identity_explicit=explicit, camera_calibration=camera,
                         drive_calibration=drive, session_record=session, receiver_record=receiver,
                         pending_transfer=pending, west_supported=slot == '02', notes=notes))
    return rows


def display():
    print('기체별 로컬 기록 · 장비 접속과 주행 가능 여부는 확인하지 않습니다.')
    for row in summary():
        labels = [('카메라 보정', 'camera_calibration'), ('주행 실측', 'drive_calibration'),
                  ('장비 세션', 'session_record'), ('서향 구독', 'receiver_record')]
        print('\n'+row['slot']+'호기 · '+('등록 정보 일치' if row['registered'] else '등록 확인 필요'))
        print('  '+' · '.join(name+(' 있음' if row[key] else ' 없음') for name, key in labels))
        for note in row['notes']:
            print('  - '+note)
    print('\n준비 순서   기체 등록 → 관측 확인 → 기체별 보정 → 전용 세션과 수신기 검증')
    print('2호기 주행 전에는 현재 패치 중앙 정차와 진입 방향을 현장에서 확인하세요.')
