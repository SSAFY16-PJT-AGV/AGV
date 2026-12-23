"""Read-only local summary. Run python -B -m field02.calibration_report [--json]."""
import argparse
import json
import math
from pathlib import Path
import uuid

from agv.nav import NavMap


ROOT = Path(__file__).resolve().parents[1]
TRIALS = ROOT / '.field' / '02' / 'trials'
MAP = ROOT / 'maps' / 'mat_ssafy_v3.json'
ROUTE = ('N06', 'J06', 'J07', 'N03', 'N02')


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError('missing or invalid local record')
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError('invalid local record')
    return value


def _route(graph):
    edges = ('E7', 'E8', 'E9', 'E10')
    if (graph.map_id != 'mat_ssafy_v3' or graph.version != 0
            or graph.route_edges(ROUTE) != set(edges)):
        raise ValueError('unexpected map')
    lengths = []
    for key, start, end in zip(edges, ROUTE, ROUTE[1:]):
        edge = graph.edges[key]
        if ((edge['from'], edge['to'], edge['dir']) != (start, end, 'f')
                or edge['spur'] or not math.isfinite(edge['len']) or edge['len'] <= 0):
            raise ValueError('unexpected route')
        lengths.append(edge['len'])
    return dict(nodes=list(ROUTE), n06_to_n03_mm=round(sum(lengths[:3]), 1),
                n03_to_n02_mm=round(lengths[3], 1), total_mm=round(sum(lengths), 1))


def _speed(trial, speed, result):
    # Reapply the team's two-edge interpolation to the recorded trace.
    from .east_drive import crossing_speed
    sample = crossing_speed(result['return_trace'])
    if (not sample or speed.get('robot') != 'physical-2' or speed.get('trial_id') != trial
            or speed.get('source') != 'post_run_yellow_edges'
            or any(speed.get(k) != value for k, value in sample.items())):
        raise ValueError('yellow crossing does not match recorded speed')
    rates = sample['per_row_mm_s']
    span = max(rates) - min(rates)
    return dict(crossings=1, rows=len(rates), patch_mm=sample['length_mm'],
                median_mm_s=sample['mm_s'], min_mm_s=min(rates), max_mm_s=max(rates),
                range_mm_s=round(span, 3), range_over_median_pct=round(100*span/sample['mm_s'], 2))


def _center(trial, speed, result, arrival):
    if (arrival.get('trial_id') != trial or arrival.get('robot') != 'physical-2'
            or arrival.get('target') != 'N06'
            or not all(arrival.get(k) is True for k in
                       ('motion_detected', 'stop_commanded', 'stopped_confirmed', 'reached_confirmed'))
            or '정중앙' not in arrival.get('reason', '')
            or result.get('reference') != '27B yellow crossing'
            or result.get('measured_mm_s') != speed['median_mm_s']
            or result.get('stop_commanded') is not True or result.get('motion_detected') is not True
            or result.get('offset_mm') != result.get('estimated_mm')
            or any(type(result.get(k)) not in (int, float) or not math.isfinite(result[k])
                   or result[k] <= 0 for k in ('goal_mm', 'estimated_mm'))):
        raise ValueError('unconfirmed center stop')
    return dict(operator_centered_stops=1, goal_mm=result['goal_mm'],
                estimated_mm=result['estimated_mm'], measured_distance_mm=None,
                center_error_mm=None, repeatability_mm=None)


def report(trials=TRIALS):
    """Return only aggregate values. Never copy IDs, timestamps or free text."""
    data = dict(map=_route(NavMap.load(str(MAP))), speed_27b=None, stop_28=None)
    try:
        # The trial launcher reserves a single deterministic offset trial.
        # Avoid choosing an unrelated speed observation based on file age.
        pairs = []
        for path in trials.glob('*/speed.json'):
            origin = path.parent
            if origin.is_symlink() or len(origin.name) != 32:
                continue
            try:
                stop = trials / uuid.uuid5(uuid.UUID(origin.name), 'yellow-offset').hex
            except ValueError:
                continue
            if stop.is_dir() and not stop.is_symlink():
                pairs.append((origin, stop))
        if len(pairs) != 1:
            return data
        first, last = pairs[0]
        data['speed_27b'] = _speed(first.name, _read(first/'speed.json'), _read(first/'result.json'))
        data['stop_28'] = _center(last.name, data['speed_27b'], _read(last/'result.json'),
                                  _read(last/'arrival.json'))
    except (ValueError, OSError, KeyError, IndexError, TypeError, ImportError):
        # Local evidence may not be present on another checkout.
        pass
    return data


def text_report(data):
    speed, stop, route = data['speed_27b'], data['stop_28'], data['map']
    lines = ['2번 기체 주행 측정 요약']
    if speed:
        lines.append(('27B · 노란 패치 {patch_mm}mm를 한 번 통과한 영상의 {rows}개 행에서 '
                      '측정한 속도 중앙값은 {median_mm_s:.2f}mm/s입니다.').format(**speed))
        lines.append(('행별 속도는 {min_mm_s:.3f}~{max_mm_s:.3f}mm/s이며 최댓값과 최솟값 차이는 '
                      '{range_mm_s:.3f}mm/s로 중앙값의 {range_over_median_pct:.2f}%입니다.').format(**speed))
    else:
        lines.append('27B · 노란 패치의 양쪽 변과 속도 기록을 대조할 수 없습니다.')
    if stop:
        lines.append(('28 · N06 중앙 정차를 현장에서 1회 확인했습니다. 마지막 구간의 목표는 '
                      '{goal_mm:g}mm, 27B 속도로 추정한 이동 거리는 {estimated_mm:g}mm입니다.').format(**stop))
    else:
        lines.append('28 · 27B와 연결되는 중앙 정차 확인 기록을 검증할 수 없습니다.')
    lines.append('독립적인 거리 실측과 반복 시험이 없어 중앙 정차 오차와 반복 정밀도는 알 수 없습니다.')
    lines.append('지도상 본선 경로는 ' + ' → '.join(route['nodes']) + '입니다.')
    lines.append(('N06에서 N03까지 {n06_to_n03_mm:.1f}mm, N03에서 N02까지 '
                  '{n03_to_n02_mm:.1f}mm로 총 {total_mm:.1f}mm입니다. 제자리 회전은 제외했습니다.').format(**route))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--json', action='store_true', help='측정 요약을 JSON으로 표시')
    args = parser.parse_args(argv)
    try:
        data = report()
    except (ValueError, OSError, KeyError, TypeError):
        parser.error('팀 지도에서 N06 → N03 → N02 경로를 확인할 수 없습니다.')
    print(json.dumps(data, ensure_ascii=False, allow_nan=False) if args.json else text_report(data))
    return 0 if data['stop_28'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
