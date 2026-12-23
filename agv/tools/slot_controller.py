"""Jetson에서 준비 자세의 제어기 상태와 실측값을 읽기 전용으로 확인한다."""
import argparse
import json
import sys

from ..nav import NavMap
from ..slot_map import SlotMap
from ..task import slot_pose
from ..task.servo_init_controller import ServoCommunicationError


def _describe(slots, shelf):
    layout = slots.binding(shelf)
    arc = slots.arc(shelf)
    rows = []
    for k, number in enumerate(layout['slot_ids'], 1):
        row = dict(slot=k, slot_id=number)
        if arc is not None:
            frame = arc.frame(k)
            x, y = frame.point(arc.target_radius_mm - arc.front_radius_mm)
            row.update(yaw_deg=frame.yaw_deg,
                       center_from_arc_mm=[round(x + arc.front_radius_mm, 2), round(y, 2)])
        rows.append(row)
    return dict(map_id=slots.map_ref, layout={shelf: layout}, slots=rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--read', action='store_true', help='5축 레지스터 한 번 읽기')
    mode.add_argument('--check', metavar='FILE', help='프로필과 현재 주행 자세 대조')
    mode.add_argument('--capture-start', action='store_true', help='주행 자세의 목표와 속도 기록')
    mode.add_argument('--capture-ready', nargs=2, metavar=('SHELF', 'SLOT'),
                      help='현재 준비 자세를 측정하여 해당 칸의 값으로 출력')
    mode.add_argument('--layout', metavar='SHELF', help='장비 연결 없이 지도와 선반 도면의 칸 배치 확인')
    parser.add_argument('--map', help='운행할 지도 JSON 파일')
    parser.add_argument('--robot', help='--check에 사용할 차량 ID')
    args = parser.parse_args(argv)
    if (args.check is not None) != bool(args.robot):
        parser.error('--check와 --robot은 함께 사용하세요.')
    if any(v is not None for v in (args.check, args.capture_ready, args.layout)) != bool(args.map):
        parser.error('--layout, --check 또는 --capture-ready를 사용할 때만 --map을 함께 지정하세요.')
    try:
        if args.map:
            slots = SlotMap(NavMap.load(args.map))
        if args.layout is not None:
            result = _describe(slots, args.layout)
        elif args.check is not None:
            profile = slot_pose.load_profile(args.check, args.robot, slots)
            with profile.connect():
                result = dict(robot=args.robot, map_id=slots.map_ref, start_verified=True)
        elif args.read:
            result = dict(axes=slot_pose.read_axes())
        elif args.capture_start:
            result = dict(measured=False, round_trip_verified=False, **slot_pose.capture_start())
        else:
            shelf, key = args.capture_ready
            slot = int(key)
            if key != str(slot):
                raise ValueError('칸 번호 형식을 확인하세요.')
            slots.destination(shelf, slot)
            binding = slots.binding(shelf)
            result = dict(measured=False, round_trip_verified=False, map_id=slots.map_ref,
                          ready={shelf: {key: slot_pose.capture_ready()}})
            if binding['arc'] is not None:
                result['layout'] = {shelf: binding}
    except (ImportError, OSError, ValueError, RuntimeError, AttributeError, KeyError,
            TypeError, ServoCommunicationError) as exc:
        print('서보 점검 실패. %s' % exc, file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
