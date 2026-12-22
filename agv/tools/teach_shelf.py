"""원호형 선반 교정. 서보의 실측 위치만 기록한다. Python 3.6 이상."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import select
from statistics import median
import sys
import tempfile
import time

from .. import arm, robotcfg
from ..task.field_owner import port_holders
from ..task.onboard_server_entry import open_physical_port
from ..task.servo_init_controller import MAX_SNAPSHOT_SECONDS, SDKAdapter, ServoCommunicationError


AXES = range(1, 6)
MAX_SPAN = 2
FORMAT = 'arc_shelf.v1'
SHELVES = tuple('N%02d' % n for n in range(1, 7))
ACTIONS = (
    ('pan', '방향'), ('ready', '준비'), ('approach', '접근'), ('grasp', '집기'),
    ('close', '닫기'), ('lift', '들기'), ('carry', '운반'), ('place', '놓기'),
    ('release', '열기'), ('retreat', '복귀'),
)
LABELS = dict(ACTIONS)
COMMANDS = {word: key for n, (key, label) in enumerate(ACTIONS, 1)
            for word in (key, label, str(n))}
ERRORS = (OSError, ValueError, RuntimeError, ServoCommunicationError)


def load_sdk():
    arm._add_scsctrl_path()
    try:
        from SCSCtrl import scservo_sdk
        return scservo_sdk
    except ImportError as exc:
        raise RuntimeError('Jetson의 SCSCtrl과 pyserial 설치 경로를 확인하세요. %s' % exc)


@contextmanager
def read_bus():
    """Use the local SC adapter, with no torque initialization or homing."""
    if port_holders(arm.DEVICE):
        raise RuntimeError('서보 포트를 다른 프로그램이 사용 중입니다.')
    scs = load_sdk()
    port = open_physical_port(scs, arm.DEVICE)
    try:
        expected = '/proc/%d/fd/%d' % (os.getpid(), port.port.ser.fileno())

        def exclusive():
            return port_holders(arm.DEVICE) == [expected]

        if not exclusive():
            raise RuntimeError('서보 포트 소유자를 확인할 수 없습니다.')
        sdk = SDKAdapter(scs.PacketHandler(1), port.port)
        if sdk.verify_codec().get('ok') is not True:
            raise RuntimeError('서보 통신 형식을 확인할 수 없습니다.')
        yield sdk, exclusive
    finally:
        port.close()


def read_positions(sdk, exclusive):
    """Read one complete set. A live preview may show an arm still in motion."""
    if sdk.recovery_required or not exclusive():
        raise RuntimeError('서보 포트를 단독으로 사용할 수 없습니다.')
    deadline = time.monotonic() + MAX_SNAPSHOT_SECONDS
    rows = {}
    for axis in AXES:
        row = sdk.read_axis(axis, time.monotonic, deadline)
        if (not isinstance(row, dict) or type(row.get('position')) is not int or
                not 0 <= row['position'] <= 1023 or row.get('torque') not in (0, 1) or
                row.get('moving') not in (0, 1) or row.get('fault') != 0):
            raise RuntimeError('%d번 서보의 위치 또는 상태를 확인할 수 없습니다.' % axis)
        rows[axis] = row
    if time.monotonic() >= deadline or sdk.recovery_required or not exclusive():
        raise RuntimeError('서보 응답 지연 또는 포트 점유 변경이 감지됐습니다.')
    return rows


def capture(sdk, exclusive):
    """Torque may be off. A goal left by the controller is not a measurement."""
    samples = []
    for index in range(3):
        if index:
            time.sleep(.08)
        rows = read_positions(sdk, exclusive)
        for axis, row in rows.items():
            if row['moving']:
                raise RuntimeError('%d번 서보가 움직이는 중입니다.' % axis)
            if samples and samples[0][axis]['torque'] != row['torque']:
                raise RuntimeError('%d번 서보 토크 상태가 바뀌었습니다.' % axis)
        samples.append(rows)
    stamp = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    pose = dict(captured_at_utc=stamp,
                ticks={}, degrees={}, span_ticks={}, torque={})
    for axis in AXES:
        values = [sample[axis]['position'] for sample in samples]
        span = max(values) - min(values)
        if span > MAX_SPAN:
            raise RuntimeError('%d번 서보 실측 편차가 %d틱입니다. 정지 후 다시 측정하세요.' % (axis, span))
        key = str(axis)
        pose['ticks'][key] = median(values)
        pose['degrees'][key] = arm.raw_to_deg(pose['ticks'][key])
        pose['span_ticks'][key] = span
        pose['torque'][key] = samples[-1][axis]['torque']
    return pose


def record_path(robot):
    return Path(robotcfg.robot_dir(robotcfg.check_id(robot))) / 'arc_shelf.json'


def validate_record(record):
    if (not isinstance(record, dict) or record.get('shelf') not in SHELVES or
            type(record.get('slot')) is not int or not 1 <= record['slot'] <= 4 or
            not isinstance(record.get('action'), str) or record['action'] not in LABELS or
            not isinstance(record.get('captured_at_utc'), str)):
        raise ValueError('선반, 칸, 동작 또는 기록 시각이 잘못됐습니다.')
    for name, limit in (('ticks', 1023), ('span_ticks', MAX_SPAN), ('torque', 1)):
        values = record.get(name)
        if (not isinstance(values, dict) or set(values) != set(map(str, AXES)) or
                any(type(v) is not int or not 0 <= v <= limit for v in values.values())):
            raise ValueError('다섯 축의 %s 기록을 확인하세요.' % name)
    if record.get('degrees') != {k: arm.raw_to_deg(v) for k, v in record['ticks'].items()}:
        raise ValueError('각도와 실측 위치가 일치하지 않습니다.')


def history(robot):
    path = record_path(robot)
    try:
        data = robotcfg.read_json(str(path))
    except FileNotFoundError:
        return []
    if (not isinstance(data, dict) or data.get('format') != FORMAT or
            data.get('robot') != robot or not isinstance(data.get('records'), list)):
        raise ValueError('파일 형식 또는 로봇 ID가 다릅니다. %s' % path)
    for record in data['records']:
        validate_record(record)
    return data['records']


def append_pose(robot, shelf, slot, action, pose):
    """Called while holding the exclusive bus. Keep every observation in order."""
    record = dict(pose, shelf=shelf, slot=slot, action=action)
    validate_record(record)
    records = history(robot)
    records.append(record)
    path = record_path(robot)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=str(path.parent),
                                      suffix='.tmp', delete=False)
    try:
        with tmp:
            json.dump(dict(format=FORMAT, robot=robot, records=records), tmp,
                      ensure_ascii=False, indent=2, allow_nan=False)
            tmp.write('\n')
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, str(path))
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)
    return len(records)


def format_positions(ticks):
    return '  '.join('%d:%4d(%+.1f°)' % (i, ticks[str(i)], arm.raw_to_deg(ticks[str(i)]))
                     for i in AXES)


def show_history(robot, shelf):
    count = 0
    for number, pose in enumerate(history(robot), 1):
        if shelf and pose['shelf'] != shelf:
            continue
        print('#%d  %s  %s %d칸 %s  %s' % (
            number, pose['captured_at_utc'], pose['shelf'], pose['slot'],
            LABELS[pose['action']], format_positions(pose['ticks'])))
        count += 1
    print('총 %d건' % count)


def show_reading(rows):
    print('서보     위치(틱)    각도       토크    상태')
    for i in AXES:
        row = rows[i]
        print('  %d      %4d      %+6.1f°      %s    %s' % (
            i, row['position'], arm.raw_to_deg(row['position']),
            '켜짐' if row['torque'] else '꺼짐', '이동' if row['moving'] else '정지'))


def preview(bus):
    """Use the Jetson terminal's line input. Only an empty line confirms."""
    if not sys.stdin.isatty():
        show_reading(read_positions(*bus))
        return input() == ''
    print('1~5번 실측 틱 | 토크 1=켜짐 0=꺼짐 | * 이동 중')
    while True:
        rows = read_positions(*bus)
        values = '  '.join('%d:%4d%s' % (i, rows[i]['position'],
                                         '*' if rows[i]['moving'] else ' ') for i in AXES)
        torque = ''.join(str(rows[i]['torque']) for i in AXES)
        print('\r%s  토크 %s   ' % (values, torque), end='', flush=True)
        if select.select([sys.stdin], [], [], .15)[0]:
            return input() == ''


def show_help():
    print('왼쪽부터 1~4칸. 칸 번호와 동작을 입력하세요. 예) 1 집기 / 1 grasp / 1 4')
    for offset in (0, 5):
        print('  '.join('%d %s(%s)' % (i, label, key)
                        for i, (key, label) in enumerate(ACTIONS[offset:offset+5], offset+1)))
    print('r 현재 위치  |  w 연속 보기  |  l 기록 목록  |  h 도움말  |  q 종료')


def session(robot, shelf):
    print('%s  %s  기존 기록 %d건' % (robot, shelf,
                                    sum(p['shelf'] == shelf for p in history(robot))))
    print('이 도구는 팔을 움직이거나 토크를 바꾸지 않습니다. 토크가 켜진 축을 손으로 밀지 마세요.')
    show_help()
    while True:
        words = input('\n%s > ' % shelf).lower().split()
        try:
            if words == ['q']:
                return
            if words == ['l']:
                show_history(robot, shelf)
            elif words == ['r']:
                with read_bus() as bus:
                    show_reading(read_positions(*bus))
            elif words == ['w']:
                print('연속 보기만 합니다. Enter로 돌아갑니다.')
                with read_bus() as bus:
                    preview(bus)
            elif len(words) == 2 and words[0] in ('1', '2', '3', '4') and words[1] in COMMANDS:
                slot, action = int(words[0]), COMMANDS[words[1]]
                print('%s %d칸 %s | Enter 측정·추가 저장 / x Enter 취소' %
                      (shelf, slot, LABELS[action]))
                with read_bus() as bus:
                    if not preview(bus):
                        print('취소했습니다.')
                        continue
                    pose = capture(*bus)
                    number = append_pose(robot, shelf, slot, action, pose)
                    print('#%d 저장됨  %s' % (number, format_positions(pose['ticks'])))
            else:
                show_help()
        except ERRORS as exc:
            print('\n처리할 수 없습니다. %s' % exc)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robot', help='로봇 ID. 생략하면 AGV_ROBOT_ID 또는 robot_id 사용')
    parser.add_argument('--shelf', type=str.upper, choices=SHELVES, help='기록할 선반')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--read', action='store_true', help='다섯 축을 한 번 읽고 종료')
    mode.add_argument('--list', action='store_true', help='장비 연결 없이 저장한 기록 조회')
    args = parser.parse_args(argv)
    try:
        if args.read:
            with read_bus() as bus:
                show_reading(read_positions(*bus))
            return 0
        robot, _ = robotcfg.robot_id(args.robot)
        if not robot:
            parser.error('로봇 ID가 필요합니다. 예) --robot physical-1')
        print('기록 파일  %s' % record_path(robot))
        if args.list:
            show_history(robot, args.shelf)
        elif args.shelf:
            session(robot, args.shelf)
        else:
            parser.error('기록할 선반을 지정하세요. 예) --shelf N01')
    except ERRORS as exc:
        print('실행을 중단했습니다. %s' % exc)
        return 1
    except (EOFError, KeyboardInterrupt):
        print('\n교정을 종료합니다.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
