"""Local operator console for a single empty westbound N06 to N03 release."""
from http.client import HTTPConnection, HTTPException
import json
import math
from pathlib import Path
import re
import sys
import time

from .active_station import active_folder


ROOT = Path(__file__).resolve().parents[1] / '.field' / '02'
PORT = 8790
MOVE = '이동 N03'
CONFIRM = '현장 확인'
MARK = 'operator-n03.attempt'
MAP = 'mat_ssafy_v3@v0'
ROUTE = ['N06', 'J06', 'J07', 'N03']
ERRORS = (OSError, HTTPException, ValueError, TypeError, OverflowError, RuntimeError)


def _request(command=None, key=None):
    """Same loopback contract as Send-Transit.ps1. No proxy, redirects or retry."""
    conn = HTTPConnection('127.0.0.1', PORT, timeout=3 if command is None else 4)
    try:
        if command is None:
            conn.request('GET', '/status')
        else:
            headers = {'Content-Type': 'application/json'}
            if command == MOVE and key is not None and _tty():
                headers['X-Transit-Key'] = key
            elif command != '정지' or key is not None:
                raise ValueError('invalid command')
            payload = json.dumps({'command': command}, ensure_ascii=False).encode('utf8')
            conn.request('POST', '/command', body=payload, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('station refused request')
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError('oversize station response')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('invalid station response')
        return data
    finally:
        conn.close()


def _status():
    state = _request()
    robot = state.get('robot')
    if not isinstance(robot, dict) or robot.get('id') != 'AGV_02':
        raise ValueError('wrong station')
    return state


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _live_record(folder, state):
    # /status has no PC session ID. Bind to the accepted receiver sample
    # recorded under the station lock, never just to the newest folder.
    path = folder / 'arrivals.jsonl'
    if path.resolve(strict=True) != path:
        return False
    with path.open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 65536))
        lines = stream.read(65536).splitlines()
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:  # partial line at a read boundary
            continue
        if not isinstance(row, dict) or row.get('kind') in ('conn', 'event', 'obs'):
            return False
        if row.get('kind') != 'state':
            continue
        # Never search past a newer report for an older matching snapshot.
        wall = row.get('wall')
        return (row.get('accepted') is True and row.get('data') == state['last']
                and _number(wall) and 0 <= time.time() - wall < .5
                and row.get('phase') == 'READY' and row.get('link') == 'ONLINE'
                and row.get('status') == 'IDLE' and isinstance(row.get('row'), dict)
                and row['row'].get('id') == 'AGV_02')
    return False


def _match(state, ticket):
    if ticket is not None and not re.fullmatch('[a-f0-9]{32}', ticket):
        return None
    names = [ROOT / ('transit-' + ticket)] if ticket else ROOT.glob('transit-*')
    found = []
    for parent in names:
        if not re.fullmatch('transit-[a-f0-9]{32}', parent.name):
            continue
        try:
            folder = active_folder(parent)
            config = folder / 'session.json'
            key = folder / 'local.key'
            if (config.resolve(strict=True) != config or config.stat().st_size > 4096
                    or key.resolve(strict=True) != key or not key.is_file()):
                continue
            cfg = json.loads(config.read_bytes())
            if (not isinstance(cfg, dict) or cfg.get('slot') != '02'
                    or cfg.get('robot_id') != 'physical-2' or cfg.get('editor_port') != PORT
                    or 'stops' in cfg or not re.fullmatch('[0-9a-f]{16}', cfg.get('session', ''))):
                continue
            # FieldStation._reset keeps the local key and emergency flag in
            # the original folder, but moves the order journal to a new ID.
            journal, session = folder, cfg['session']
            reset = (parent if folder == parent / 'session' else folder) / 'west-session.json'
            if reset.exists() or reset.is_symlink():
                if reset.resolve(strict=True) != reset or reset.stat().st_size > 4096:
                    continue
                info = json.loads(reset.read_bytes())
                if (not isinstance(info, dict) or info.get('previous') != session
                        or not re.fullmatch('[0-9a-f]{16}', info.get('session', ''))
                        or info['session'] == session):
                    continue
                session = info['session']
                journal = folder / session
            elif any(re.fullmatch('[0-9a-f]{16}', p.name) for p in folder.iterdir()):
                continue
            if _live_record(journal, state):
                found.append((folder, journal, session, state['last']['robot_session']))
        except ERRORS:
            continue
    return found[0] if len(found) == 1 else None


def _fresh(state):
    age, capture = state['robot'].get('age'), state.get('captured_at')
    return (_number(age) and 0 <= age < .5 and _number(capture)
            and 0 <= time.time() - capture < .5)


def readiness(state, ticket=None):
    """Return (folder, journal, PC session, receiver session) or a safe explanation."""
    return _confirmed_readiness(state, ticket, 'N06', 'E6', 'fwd',
                                dict(x=1493., y=868., th=-178.9, src='node'),
                                'N06 중앙의 서향 정차 확인이 필요합니다.',
                                'N06 서향 정차 확인 · N03까지 빈 차 이동 가능')


def _confirmed_readiness(state, ticket, node, entry, direction, pose, mismatch, ready):
    """Compare a trusted map pose with the receiver, display and live station journal."""
    row, last = state['robot'], state.get('last')
    if state.get('sent') is not False:
        return None, '이미 요청한 세션이거나 주문 상태를 확인할 수 없습니다.'
    if state.get('broker') is not True or state.get('editor') is not True:
        return None, '주행 관제의 브로커와 감시 연결을 확인하세요.'
    if (state.get('phase') != 'READY' or row.get('id') != 'AGV_02' or row.get('link') != 'ONLINE'
            or row.get('status') != 'IDLE' or not isinstance(last, dict) or not _fresh(state)):
        return None, '2호기 수신기의 새 정차 보고가 필요합니다. 허용 시간은 0.5초 미만입니다.'
    if (state.get('last_confirmed') != {'node': node, 'entry': entry}
            or row.get('node') != node or last.get('last_node') != node or last.get('dir') != direction
            or last.get('pose') != pose
            or pose.get('src') != ('start' if (node,entry,direction)==('D08','E_D08',None) else 'node')
            or row.get('position') != dict(x=pose['x']/1000, y=pose['y']/1000, yaw=pose['th'])):
        return None, mismatch
    if (last.get('status') != 'IDLE' or last.get('map_id') != MAP
            or last.get('robot_id', 'physical-2') != 'physical-2'
            or not isinstance(last.get('robot_session'), str)
            or not re.fullmatch('[0-9a-f]{16}', last['robot_session'])
            or not _number(last.get('ts')) or last.get('hold_ready') is not True
            or type(last.get('obs_id')) is not int or last['obs_id'] != 0
            or any(last.get(k, False) is not None for k in
                   ('edge', 'next_node', 'progress', 'order_id', 'seq', 'released_until',
                    'error', 'rejected', 'task', 'carrying'))):
        return None, '빈 차, 지도, 정지 요청 구독과 주문 이력을 확인하세요.'
    match = _match(state, ticket)
    if not match:
        return None, '현재 2호기 보고와 일치하는 세션을 하나로 확인할 수 없습니다.'
    if (match[0] / 'STOP').exists() or any((match[1] / name).exists() for name in ('submitted.json', MARK)):
        return None, '사용했거나 정지한 세션입니다. 이동을 다시 보내지 않습니다.'
    if not _fresh(state):
        return None, '검사 중 보고가 만료됐습니다.'
    return match, ready


def _show(state, reason):
    row = state['robot']
    phase = state.get('phase')
    if phase not in ('WAIT', 'READY', 'TO_N03', 'PARKED', 'STOP', 'HOLDING', 'HELD',
                     'RECOVERY', 'FAILED', 'LOCATING', 'REPLAN', 'DONE'):
        phase = '확인 필요'
    link = row.get('link')
    status = row.get('status')
    node = row.get('node')
    if phase == 'HOLDING':
        # The station conservatively reports MOVING even for a stop that
        # preempted acceptance. Neither travel nor standstill is confirmed.
        status = '정차 미확인'
        reason = '정지 요청 중 · 실제 정차는 아직 확인되지 않았습니다.'
    elif phase == 'TO_N03' and state.get('sent') is True:
        reason = 'N03 주문 접수 · 현장에서 차량을 계속 확인하세요.'
    elif phase == 'PARKED' and node == 'N03' and status == 'IDLE' and link == 'ONLINE':
        reason = 'N03 정차 보고 · 실제 위치와 정차를 확인하세요.'
    print('2호기  |  관제', phase, '|  연결', link if link in ('ONLINE', 'STALE', 'OFFLINE') else '미확인',
          '|  차량', status if status in ('IDLE', 'MOVING', 'ERROR', 'WAITING', '정차 미확인') else '미확인',
          '|  지도', node if node in ROUTE else '미확인')
    print('브로커', '연결' if state.get('broker') is True else '끊김',
          '|  감시', '연결' if state.get('editor') is True else '끊김', '| ', reason)


def _stop():
    try:
        _status()  # Stop does not depend on freshness, a movement key or a matched order.
        phase = _request('정지').get('phase')
        if phase == 'HOLDING':
            print('관제가 정지 요청을 받았습니다. 실제 정차는 아직 확인되지 않았습니다.')
        elif phase in ('READY', 'WAIT', 'PARKED'):
            print('관제에 진행 중인 이동 주문이 없습니다. 실제 정차를 현장에서 확인하세요.')
        else:
            print('차량의 정차 여부를 확인할 수 없습니다. 현장에서 즉시 확인하세요.')
    except ERRORS:
        print('정지 요청을 확인할 수 없습니다. 현장에서 즉시 차량을 확인하세요.')
    print('정지 요청은 지연될 수 있습니다. 위험하면 현장에서 즉시 전원을 차단하세요.')


def _tty():
    return sys.stdin.isatty() and sys.stdout.isatty()


def _move(ticket):
    if not _tty():
        return
    first = _status()
    match, reason = readiness(first, ticket)
    _show(first, reason)
    if not match:
        return
    print('2호기 빈 차 · N06 → J06 → J07 → N03 · 팔 동작 없음')
    print('현장에서 N06 중앙 서향 정차, 전 구간에 사람과 장애물 없음, 즉시 전원 차단 가능 여부를 확인하세요.')
    start = time.monotonic()
    answer = input('모두 확인했다면 20초 안에 «현장 확인» 입력 · 정지 요청은 «정지» · 그 외 취소 > ')
    if answer == '정지':
        _stop()
        return
    if answer != CONFIRM or not _tty() or not 0 <= time.monotonic() - start < 20:
        print('이동을 취소했습니다.')
        return
    state = _status()
    current, reason = readiness(state, ticket)
    if (not current or current != match or state['last']['ts'] < first['last']['ts']):
        print('보고 또는 세션이 바뀌어 이동을 취소했습니다.')
        return
    folder, journal, session, _ = match
    keyfile = folder / 'local.key'
    if keyfile.resolve(strict=True) != keyfile or keyfile.stat().st_size > 80:
        raise ValueError('invalid key file')
    key = keyfile.read_text('ascii').strip()
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('invalid station key')
    # The server also reserves submitted.json. Keep this independent attempt
    # marker even on a timeout or a crash, including across console restarts.
    with (journal / MARK).open('xb') as marker:
        marker.write(b'N06 E6 -> N03\n')
    if (not _tty() or active_folder(folder.parent) != folder or not _fresh(state)
            or time.monotonic() - start >= 20
            or (journal / 'submitted.json').exists() or (folder / 'STOP').exists()):
        print('출발 조건이 바뀌었습니다. 이 세션에서는 이동을 다시 보내지 않습니다.')
        return
    try:
        result = _request(MOVE, key)
        expected = dict(order_id=session + '-transit', seq=1, map_id=MAP, nodes=ROUTE,
                        released_until='N03', action_at_end={'type': 'none'})
        if result != expected or type(result['seq']) is not int:
            raise ValueError('unexpected order')
    except ERRORS:
        print('이동 접수 여부가 불확실합니다. 재전송하지 말고 차량과 상태를 확인하세요. 필요하면 «정지»를 입력하세요.')
        return
    print('관제가 N03 이동 주문을 접수했습니다. «상태»로 진행을 확인하세요. 정지 요청은 «정지»입니다.')


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) > 1 or (args and not re.fullmatch('[0-9a-f]{32}', args[0])):
        print('AGV.cmd의 02 메뉴를 선택하고 관제 화면에서 명령을 입력하세요.')
        return 2
    ticket = args[0] if args else None
    print('2호기 빈 차 관제 · 127.0.0.1:8790 · 종료해도 차량은 멈추지 않습니다.')
    print('위험하면 원격 정지를 기다리지 말고 현장에서 즉시 전원을 차단하세요.')
    command = '상태'
    try:
        while True:
            try:
                if command == '상태':
                    state = _status()
                    _show(state, readiness(state, ticket)[1])
                elif command == '정지':
                    _stop()
                elif command == MOVE:
                    _move(ticket)
                elif command == '종료':
                    return 0
                else:
                    print('지금은 «이동 N03»만 지원합니다.')
            except ERRORS:
                print('2호기 관제 또는 세션을 확인할 수 없습니다. 주행 관제와 2호기 수신기를 확인하세요.')
            if not _tty():
                return 0
            command = input('\n상태  /  이동 N03  /  정지  /  종료 > ')
    except (EOFError, KeyboardInterrupt):
        print('\n콘솔만 종료합니다. 실제 차량 상태를 확인하세요.')
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
