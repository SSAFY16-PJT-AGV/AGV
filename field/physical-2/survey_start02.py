"""Physical-2 pre-drive pose check for the unchanged final/one-click tree."""
import argparse
from collections import deque
import fcntl
import os
import json
from pathlib import Path
import signal
import sys
import time
import traceback

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE / 'agv-e8954d6'
# Use the provisioned Jetson identity. No ID file is bundled or generated.
ID_FILE = os.environ.get('AGV02_ID_FILE', '')
CONFIG = HERE / 'physical-2.json'
MAP = ROOT / 'maps/mat_ssafy_v3.json'

# 1·2호기 담당자 인수인계 — 5번 카메라 상하축 (서보 원시 틱)
# 1호기 514는 physical-1/carry.json의 정지 자세(drive_verified=false)와
# 현장 지정 기준이다. 이 파일은 2호기 전용이며 1호기에는 명령을 보내지 않는다.
# 2호기는 514에서 1호기보다 위를 바라봐 758을 주행 보정 기준으로 사용한다.
# 758에서 두 화면이 일치하는지, 틱 증가 시 두 기체가 반대로 도는지는 미확인.
# 기준점 차이 244틱만으로 회전 방향이나 전 구간 보정량을 정하지 않는다.
CAMERA_TICKS = {'physical-1': 514, 'physical-2': 758}
TILT = CAMERA_TICKS['physical-2']
# 2호기 정지 실측: 목표 758, 토크 ON, 753틱에서 안정됨. 목표 레지스터는 758 고정.
TILT_TOL_TICKS = 5  # 약 1.06도. 정지·토크·위치 안정성 검사는 별도로 유지한다.
# 모든 주행 명령의 기본 자세. 1·2·3번은 carry.json, 5번은 기체별 기준.
# 4번 그리퍼는 제어하지 않는다. 출발 뒤에는 각 서보가 토크 ON으로 목표를 유지한다.
DRIVE_TICKS = {'1': 514, '2': 570, '3': 496, '5': TILT}

# 첫 작업 출발지: 1호기는 N07 T자 지선 끝 D07, 2호기는 맞은편 N08 T자 지선 끝 D08.
# 이후 작업은 실제 정차 노드와 방향을 이어받는다. 복귀 명령 때만 각자 출발지로 간다.
# pick은 D08 출차 또는 지정한 본선 구간에서 시작한다.

# 후속 보정 순서
# 1. 현재는 758 고정, 토크 ON으로 직선·곡선·색 패치 정지 위치를 먼저 기록한다.
# 2. 같은 바닥 기준선에 각각 정차해 1번 받침을 정렬하고, 간섭 없는 범위에서
#    5번 틱을 같은 방향으로 조금 바꿨을 때 기준선의 영상 y 변화 부호를 비교한다.
#    반전 확인 전에는 자동 부호 변환을 하지 않는다. 이후 기체별 영점과 방향을
#    따로 기록하고, 반복 실측한 위치 편차로 허용 틱을 결정한다.
# 3. 기준 틱 변경 후 tilt → prepare → view 순으로 확인한다. physical-2.json의
#    geom.ctrl_ahead_mm=278, patch_ahead_mm=260은 이전 24.8도 기준이다.
#    새 시야에서 두 거리를 다시 재고 색 패치 중앙 정차를 양방향으로 확인한다.
sys.path.insert(0, str(ROOT))
from agv import arm, explore, robotcfg
from agv.nav import NavMap, Navigator
from agv.tools import teach_shelf


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def check_tilt(sdk, exclusive, preview=False):
    row = teach_shelf.read_positions(sdk, exclusive)[5]
    print('AXIS5 target=%d goal=%d actual=%d torque=%d moving=%d' %
          (TILT, row['goal'], row['position'], row['torque'], row['moving']), flush=True)
    ready = (row['torque'] == 1 and row['goal'] == TILT and not row['moving']
             and abs(row['position']-TILT) <= TILT_TOL_TICKS)
    if preview and not ready:
        print('VIEW ONLY: camera hold unconfirmed; no motion. Do not calibrate from this view.')
        return
    require(ready, 'check camera position and torque')


def prepare(sdk, exclusive, target, before, camera_only=False):
    def owned():
        require(exclusive() and not sdk.recovery_required, 'servo bus unavailable')

    def torque(axis, on):
        owned()
        result = sdk.packet.write1ByteTxRx(sdk.port, axis, arm.ADDR_TORQUE, int(on))
        require(tuple(result) == (0, 0), 'torque write failed: %d' % axis)
        require(sdk.read_axis(axis)['torque'] == int(on), 'torque not confirmed: %d' % axis)

    def word(axis, addr, value, key):
        owned()
        sdk.write_word(axis, addr, value)
        row = sdk.read_axis(axis)
        require(row[key] == value and not row['fault'], 'servo write failed: %d' % axis)

    adjusting_camera = False
    try:
        fresh = teach_shelf.capture(sdk, exclusive)
        require(fresh['torque'] == before['torque'] and
                all(abs(fresh['ticks'][k]-v) <= 2 for k, v in before['ticks'].items()),
                'pose changed during confirmation')
        for axis in ((5,) if camera_only else (3, 2, 1, 5)):
            k = str(axis)
            row = teach_shelf.read_positions(sdk, exclusive)[axis]
            require(not row['moving'] and abs(row['position']-before['ticks'][k]) <= 2,
                    'pose changed before alignment')
            goal = DRIVE_TICKS[k]
            tolerance = TILT_TOL_TICKS if axis == 5 else 2
            if (abs(row['position']-goal) <= tolerance and row['torque']
                    and row['goal'] == goal):
                continue
            adjusting_camera = axis == 5
            print('ALIGN axis=%d from=%d to=%d' % (axis, row['position'], goal), flush=True)
            if not row['torque']:
                word(axis, 42, row['position'], 'goal')
            word(axis, 46, 150, 'speed')
            if not row['torque']:
                torque(axis, True)
            word(axis, 42, goal, 'goal')
            time.sleep(1.5)
            actual = teach_shelf.read_positions(sdk, exclusive)[axis]
            if axis == 5:
                print('TILT CHECK goal=%d actual=%d torque=%d moving=%d' %
                      (actual['goal'], actual['position'], actual['torque'], actual['moving']), flush=True)
            require(not actual['moving'] and actual['torque'] == 1 and
                    abs(arm.raw_to_deg(actual['position'])-target[k]) <= arm.POSE_TOL_DEG,
                    'axis %d did not settle' % axis)
        time.sleep(.5)
        after = teach_shelf.capture(sdk, exclusive)
        check_tilt(sdk, exclusive)
    except BaseException:
        if adjusting_camera:
            torque(5, False)
            print('Axis 5 torque OFF after failed alignment', flush=True)
        raise
    if camera_only:
        return
    rows = teach_shelf.read_positions(sdk, exclusive)
    for k, goal in DRIVE_TICKS.items():
        r = rows[int(k)]
        require(r['goal'] == goal and r['torque'] == 1 and not r['moving']
                and abs(arm.raw_to_deg(r['position'])-target[k]) <= arm.POSE_TOL_DEG
                and (k != '5' or abs(r['position']-goal) <= TILT_TOL_TICKS),
                'drive hold not confirmed: axis ' + k)
    print('DRIVE HOLD', DRIVE_TICKS, 'torque ON', flush=True)
    print('READY CHECK', after['degrees'], 'torque', after['torque'], flush=True)
    require(all(after['torque'][k] == 1 for k in ('1','2','3','5')) and
            arm.pose_diff(after['degrees'], target) <= arm.POSE_TOL_DEG,
            'drive pose unstable')
    require(abs(after['ticks']['4']-before['ticks']['4']) <= 2 and
            after['torque']['4'] == before['torque']['4'], 'gripper state changed')


# 1호기 담당자 인수인계: 아래 값은 2호기 N05 → N04 방향에서만 얻은 시험값이다.
# 2호기 카메라 목표는 758틱이다. 1호기 514틱과 시야가 같다고 가정하지 않는다.
# 1호기에서는 주행 자세로 찍은 원본 사진에서 보라색과 검은 테이프의 HSV를
# 다시 측정하고, 차축에서 조향 기준선까지의 거리와 정차 오차도 별도로 측정한다.
# 이 실행기는 physical-2 전용이다. 1호기에는 검출 원리만 참고하고 기체 검사는 유지한다.
_profile = json.loads((HERE / 'patches02.json').read_text(encoding='utf-8-sig'))
PURPLE = _profile['purple_approach']


def orange_start_view(an, previous=None, launch_min=None, green=False):
    # N01 초입: T자 아래쪽에서 양쪽 주황색보다 어두운 세로 띠를 확인한다.
    # 전역 마스크, 갈림길 판정과 다른 패치의 HSV 기준은 바꾸지 않는다.
    from copy import copy
    import numpy as np
    from agv.linecam import _runs
    def stripe(i):
        y = an.rows[i][0]
        h,s,v = np.median(an.hsv[y-1:y+2],axis=0).T
        orange = (h >= 6) & (h <= 23) & (s >= 50) & (v >= 95)
        if green:
            orange = (h>=40) & (h<=90) & (s>=55) & (v>=85)
        candidates = []
        for a,b in _runs((s < 80) & (v < 145) & ~orange, 3):
            width = b-a+1
            if not .08*an.w <= width <= .20*an.w or abs((a+b)/2-an.w/2) > .125*an.w:
                continue
            k = width//2
            if all(orange[j:j+k].mean() >= .65 and
                   np.median(v[j:j+k]) >= np.median(v[a:b+1])+18 for j in (a-k,b+1)):
                candidates.append((a,b))
        return candidates[0] if len(candidates) == 1 else None

    chain = []
    for i in range(an.ctrl_idx-2, min(an.ctrl_idx+4,len(an.rows))):
        band = stripe(i)
        if band is None:
            chain = []
            continue
        a,b = band
        if chain and max(abs(a-chain[-1][1]),abs(b-chain[-1][2])) > .035*an.w:
            chain = []
        chain.append((i,a,b))
        if len(chain) >= 4 and chain[0][0] <= an.ctrl_idx <= i:
            # 2호기 N01: T 가로선 아래 4줄의 높이(37px)가 테이프 폭보다 짧을 수 있다.
            # 이때는 가로선 위에서도 같은 세로선이 두 줄 연속 보일 때만 인정한다.
            # 위쪽은 확인에만 쓰고 조향은 아래쪽 실측 좌표만 사용한다.
            span = an.rows[i][0] - an.rows[chain[0][0]][0]
            if span < max(r-l+1 for _,l,r in chain):
                x = (a+b)*.5
                aligned = 0
                for j in range(max(0,an.ctrl_idx-9), an.ctrl_idx-3):
                    upper = stripe(j)
                    if upper and abs(sum(upper)*.5-x) <= .06*an.w:
                        aligned += 1
                        if aligned >= 2:
                            break
                    else:
                        aligned = 0
                if aligned < 2:
                    continue
            view = copy(an)
            view.rows, view.widths = list(an.rows), list(an.widths)
            view.raw, view.raw_all = list(an.raw), list(an.raw_all)
            for j,l,r in chain:
                view.rows[j] = (an.rows[j][0],[(l+r)/2.])
                view.widths[j] = [float(r-l+1)]
                view.raw[j] = view.raw_all[j] = [(l,r)]
            view.stem = None if previous is None else (an.ctrl_idx, view.raw[an.ctrl_idx][0])
            return view
    # 출발 검사와 첫 조향에도 같은 위쪽 세로선 검출을 사용한다.
    # 이전 조향점은 일치 여부 확인용이다. 사진 좌표나 과거 출력으로 전진하지 않는다.
    if previous is not None or (launch_min is not None and an.patch_fracs.get('green' if green else 'orange',0) >= launch_min):
        ref = previous if previous is not None else an.w*.5
        chain = []
        for j in range(an.ctrl_idx, max(-1, an.ctrl_idx-11), -1):
            band = stripe(j)
            if band is None or abs(sum(band)*.5-ref) > .08*an.w:
                chain = []
                continue
            if chain and max(abs(a-b) for a,b in zip(chain[-1][1],band)) > .035*an.w:
                chain = []
            chain.append((j,band))
            if len(chain) >= 4:
                near, run = chain[0]
                if an.ctrl_idx-near > 6:
                    break
                points = [sum(pair)*.5 for _,pair in chain]
                if max(points)-min(points) > .06*an.w:
                    continue
                if previous is None:
                    # 아래쪽에 다른 방향의 선이 보이면 위쪽 선만으로 출발하지 않는다.
                    for k in range(near+1, len(an.rows)):
                        lower = stripe(k)
                        if lower and abs(sum(lower)*.5-points[0]) > .08*an.w:
                            return an
                view = copy(an)
                view.stem = (near, run)
                view.n01_upper_points = points
                return view
    return an


def purple_stem(an, survey=False):
    # 조명 반사로 보라색 채도 S가 약 42~73, 검은 테이프는 약 9~19로 관측됐다.
    # 공통 패치 검출 기준 S>=90에서는 저장 사진의 보라색 비율이 1.2%에 그쳤다.
    # 양쪽에 보라색이 있는 어두운 저채도 띠가 3개 이상 연속된 가로줄에서
    # 이어져야 본선 후보로 쓴다. photo04에서 나온 x=176.5는 그 사진의 측정값이다.
    # 조향 좌표는 매 프레임 새로 계산한다. 검출 실패 시 이전 좌표로 전진하지 않는다.
    import numpy as np
    from agv.linecam import _runs
    chain = []
    best = None
    for i, (y, _) in enumerate(an.rows):
        h,s,v = np.median(an.hsv[y-1:y+2],axis=0).T
        lo, hi = PURPLE['hue']
        violet = (h >= lo) & (h <= hi) & (s >= PURPLE['patch_s_min']) & (v >= PURPLE['patch_v_min'])
        found = []
        # 2호기 758틱 N04 현장 사진: 흰 반사띠 때문에 테이프 S가 30~46까지
        # 올라간다. 순회 중에만 양쪽 보라색 띠의 채도 차이도 함께 확인한다.
        tape = ((s <= 52) & ~violet) if survey else (s <= PURPLE['tape_s_max'])
        for a,b in _runs(tape & (v < PURPLE['tape_v_max']), 2):
            width = b-a+1
            if not .08*an.w <= width <= .20*an.w or abs((a+b)/2-an.w/2) > .15*an.w:
                continue
            k = width//2
            if all(violet[j:j+k].mean() >= .65 and
                   (np.median(v[j:j+k]) > np.median(v[a:b+1])+6 or
                    (survey and np.median(s[j:j+k]) >= np.median(s[a:b+1])+22
                     and np.median(v[j:j+k]) >= np.median(v[a:b+1])-5)) for j in (a-k,b+1)):
                found.append((a,b))
        if len(found) != 1:
            chain = []
            continue
        a,b = found[0]
        if chain and max(abs(a-chain[-1][1]),abs(b-chain[-1][2])) > .04*an.w:
            chain = []
        chain.append((i,a,b))
        if len(chain) >= 3 and abs(i-an.ctrl_idx) <= 3:
            if best is None or abs(i-an.ctrl_idx) < abs(best[0]-an.ctrl_idx):
                best = (i,(a,b))
    return best


def purple_evidence(an, pc, survey=False):
    # 공통 HSV 기준을 유지하고, 양쪽 보라색과 중앙 테이프가 함께 보이는
    # 프레임에서만 기존 패치 판정 영역 안의 실제 보라색 픽셀 비율을 다시 센다.
    old = an.patch_fracs.get('purple', 0.)
    if any(c != 'purple' and f >= pc['on_frac'] for c,f in an.patch_fracs.items()):
        return old, None
    h,s,v = an.patch_roi
    lo,hi = PURPLE['hue']
    area = float(((h >= lo) & (h <= hi) & (s >= PURPLE['patch_s_min'])
                  & (v >= PURPLE['patch_v_min'])).mean())
    if area < pc['off_frac']:
        return old, None
    stem = purple_stem(an, survey)
    return (max(old,area), stem) if stem is not None else (old,None)


def route_book(pp, approve=None):
    # 지도 중심 간 거리와 모터 명령 적분 거리는 따로 보관한다.
    book = HERE/'routes-02.json'
    data = {'robot':'physical-2','map':pp.raw['map_id'],'links':{},'runs':{}}
    if book.is_file():
        old = json.loads(book.read_text(encoding='utf-8'))
        require(old['robot']==data['robot'] and old['map']==data['map'], 'route book mismatch')
        data['runs'] = old['runs']
    for start in pp.patches:
        i = pp.ring.index(start)
        for direction in (-1,1):
            path = [start]
            for n in range(1,len(pp.ring)):
                path.append(pp.ring[(i+n*direction)%len(pp.ring)])
                if path[-1] in pp.patches:
                    break
            data['links']['>'.join(path)] = round(sum(v[3] for v in pp.segments(path)),1)
    from itertools import chain
    for f in chain((ROOT/'data'/'runs').glob('*-arrive/events.jsonl'),
                   (HERE/'survey-runs').glob('*-arrive/events.jsonl')):
        name = f.parent.name
        if name in data['runs']:
            if data['runs'][name]['stop'].startswith('N05_') and data['runs'][name]['path']=='N05>N08':
                data['runs'][name].update(path='N05',kind='near_stop')
            continue
        try:
            meta = json.loads((f.parent/'arrive-plan.json').read_text(encoding='utf-8'))
            events = [json.loads(l) for l in f.read_text(encoding='utf-8').splitlines() if l.strip()]
            first,end = events[0],events[-1]
            if (first.get('robot') != 'physical-2' or first.get('mode') != 'drive'
                    or first.get('map_hint') != data['map'] or end.get('type') != 'end'):
                continue
            ref = any(e.get('msg')=='N04_first_stop' and abs(e['ts']-1798035886.85)<.01 for e in events)
            key = '>'.join(meta['route'])
            if meta.get('near_stop'):
                key = meta['near_stop']
            data['runs'][name] = dict(path=key, resume=meta.get('resume',False),
                sec=round(end['ts']-first['ts'],3), odo_mm=end.get('odo_mm'),
                stop=end['reason'], confirmed=False, gap_mm=120 if ref else None,
                passed_j02=ref, tilt=meta.get('tilt_ticks',758 if ref else None),
                colors=[e.get('color') for e in events if e.get('type')=='patch'])
            if meta.get('near_stop'):
                data['runs'][name]['kind']='near_stop'
        except (OSError,ValueError,TypeError,KeyError,IndexError):
            continue
    if approve:
        row = data['runs'].get(approve)
        require(row and row['stop'] in ('nav_arrived','N04_purple_clear','N05_center_stop')
                and row['gap_mm'] is None and row['tilt']==TILT
                and pp.patches[row['path'].split('>')[-1]][1] in row['colors'],
                'need successful full run name, target patch and matching camera')
        row.update(confirmed=True,gap_mm=0)
    tmp = book.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,indent=2,sort_keys=True), encoding='utf-8')
    tmp.replace(book)
    return data


def j02_reference(book):
    # 현장 확인된 2호기 N01→N04 150 시험. 중앙 정차가 아닌 J02 통과만 재사용한다.
    # 파일명은 기기 시계에 따라 달라지므로 실제 1차 정지 사건으로 식별한다.
    runs = book['runs']
    for name in sorted(runs, key=lambda n:(runs[n]['confirmed'],n), reverse=True):
        row = runs[name]
        if not (row['confirmed'] or row['passed_j02']) or row['resume']:
            continue
        f = ROOT/'data'/'runs'/name/'events.jsonl'
        if not f.exists():
            f = HERE/'survey-runs'/name/'events.jsonl'
        try:
            events = [json.loads(l) for l in f.read_text(encoding='utf-8').splitlines() if l.strip()]
            if not row['confirmed'] and not any(e.get('msg') == 'N04_first_stop' and
                       abs(e['ts']-1798035886.850) < .01 for e in events):
                continue
            meta = json.loads((f.parent/'arrive-plan.json').read_text(encoding='utf-8'))
            end = events[-1]
            if not (events[0].get('robot') == 'physical-2' and events[0].get('mode') == 'drive'
                    # 당시 N01 계획에는 tilt_ticks가 없으며 현장 로그에서 758을 확인했다.
                    and meta['route'] == ['N01','J02','J03','N04'] and meta.get('tilt_ticks',758) == TILT
                    and meta.get('ctrl_mm') == 125
                    and end.get('reason') in ('nav_arrived','N04_purple_clear') and end['explorer']['final'] == 'N04'
                    and any(e.get('type') == 'patch' and e.get('color') == 'purple' for e in events)):
                continue
            points, straight, elapsed = [], [], 0.
            # 20261223-142425-arrive는 J02를 follow 상태로 통과했다.
            # 주황 출발과 J03 합류를 제외하고, 실제 좌측 본선 관측만 선별한다.
            early = next((e['ts'] for e in events if e.get('msg') == 'nav_reached_early'), end['ts'])
            t0 = events[0]['ts']
            with (f.parent/'steering.jsonl').open(encoding='utf-8') as stream:
                for line in stream:
                    r = json.loads(line)
                    elapsed += r['dt']
                    d = r.get('decision') or {}
                    if r.get('patch') == 'purple':
                        break
                    if (d.get('uncertain') or d.get('target') is None or r['lost_s']
                            or min(r['left'],r['right']) < 0 or not 0 < r['dt'] < .2):
                        continue
                    sample = (r['frame'],d['target'],r['rows'],r['left'],r['right'],r['dt'])
                    if d.get('mode') == 'branch' and d.get('choice') == 'left':
                        points.append(sample)
                    elif (d.get('mode') in ('follow','handoff') and not r.get('patch')
                          and .22 <= elapsed/max(.01,early-t0) <= .68
                          and abs(d['target']-160) <= 40 and min(r['left'],r['right']) > 0):
                        k = r['ctrl_idx']
                        band = r['rows'][k-3:k+3]
                        if sum(bool(xs) and abs(xs[0]-d['target']) <= 18 for y,xs in band) >= 3:
                            straight.append(sample)
                            if sum(len(xs)==2 and xs[1]-xs[0] >= 35 and
                                   abs(xs[0]-d['target']) <= 18 for y,xs in band) >= 2:
                                points.append(sample)
            if len(points) < 3:
                print('J02: no confirmed branch sequence, using straight-line reference only', len(straight))
                points = straight
            if len(points) >= 3:
                return f.parent.name, points
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            print('J02 reference rejected', name, str(exc))
            continue
    raise RuntimeError('J02 reference missing: need original N04_first_stop 1798035886.85 run and steering.jsonl')


def j02_match(an, previous, records):
    # 시간대로 출력을 재생하지 않는다. 현재 왼쪽 띠가 3줄 이어지고 오른쪽 갈래와
    # 분리되며 성공 영상과 같은 위치에 있는 경우에만 지금 측정한 좌표를 쓴다.
    if previous is None or an.w != 320 or an.h != 240:
        return None
    for i in range(an.ctrl_idx, max(1,an.ctrl_idx-5), -1):
        band = range(i-2,i+1)
        if any(len(an.rows[j][1]) not in (1,2) or not an.widths[j] for j in band):
            continue
        xs = [an.rows[j][1][0] for j in band]
        if (max(xs)-min(xs) > 16 or abs(xs[-1]-previous) > 18 or abs(xs[-1]-160) > 40
                or any(not 12 <= an.widths[j][0] <= 72 for j in band)):
            continue
        pairs = [j for j in band if len(an.rows[j][1]) == 2]
        if len(pairs) < 2 or any(an.rows[j][1][1]-an.rows[j][1][0] < 35 for j in pairs):
            continue
        if abs(an.rows[pairs[0]][1][1]-an.rows[pairs[-1]][1][1]) > 32:
            continue
        for frame,x,rows,left,right,dt in records:
            if len(rows) != len(an.rows) or abs(x-xs[-1]) > 18:
                continue
            if all(rows[j][0] == an.rows[j][0] and len(rows[j][1]) == 2
                   and abs(rows[j][1][0]-an.rows[j][1][0]) <= 18
                   and abs(rows[j][1][1]-an.rows[j][1][1]) <= 32 for j in pairs[:2]):
                return i, xs[-1], frame
    return None


def resume_pair(an, records):
    # 2호기 E1 정지 로그 129~131: 중앙 본선과 우측 가장자리의 지선.
    # 성공 기록의 조향점과 현재 3개 이상의 연속된 본선 측정값을 함께 확인한다.
    k = an.ctrl_idx
    if (an.w != 320 or an.h != 240 or k < 3 or k+2 >= len(an.rows)
            or max(an.patch_fracs.values(), default=0.) >= .06):
        return None
    xs = []
    for j in range(k-3,k+3):
        row = an.rows[j][1]
        if (len(row) not in (1,2) or not 145 <= row[0] <= 189
                or not 12 <= an.widths[j][0] <= 70):
            return None
        if j >= k and len(row) != 2:
            return None
        if len(row) == 2 and not 275 <= row[1] <= 319:
            return None
        xs.append(row[0])
    if max(xs)-min(xs) > 18 or not any(abs(r[1]-xs[3]) <= 18 for r in records):
        return None
    return xs[3]


def mapped_path(pp, start, via, goal):
    import hashlib
    atlas = json.loads((HERE/'full-map02.json').read_text(encoding='utf-8'))
    require(atlas['map']==pp.raw['map_id'] and atlas['map_sha256']==hashlib.sha256(MAP.read_bytes()).hexdigest(),
            'map version mismatch')
    key = '>'.join((start,via,goal))
    item = atlas['routes'].get(key)
    require(item is not None, 'check start, actual next node and destination')
    path = item['path']
    require(path[:2]==[start,via] and path[-1]==goal and len(path)==len(set(path)), 'invalid map route')
    pp.graph.route_edges(path)
    ids = [pp.edges[a,b][0] for a,b in zip(path,path[1:])]
    require(ids==item['edges'] and all(b in pp.graph.next_edges(a) for a,b in zip(ids,ids[1:])),
            'inconsistent map direction')
    print('MAP', ' -> '.join(path), 'design mm', item['map_mm'], 'forks', item['turns'], flush=True)
    return path


def main(circuit=None):
    if sys.argv[1:] == ['n05']:
        sys.argv[1:] = ['arrive','N08','--start','N05','--via','N08','--visit','--near-stop']
    if sys.argv[1:2] == ['plan']:
        import patch_plan as pp
        require(len(sys.argv)==5, 'plan START VIA GOAL')
        mapped_path(pp, *[pp.resolve(v) for v in sys.argv[2:]])
        return 0
    if sys.argv[1:] == ['reference']:
        import patch_plan as pp
        source, records = j02_reference(route_book(pp))
        print('J02 MEMORY', source, len(records), 'frames')
        return 0
    if sys.argv[1:2] == ['memory']:
        import patch_plan as pp
        require(len(sys.argv)==2 or (len(sys.argv)==4 and sys.argv[2]=='--confirm-center'),
                'memory [--confirm-center RUN_NAME]')
        data = route_book(pp, sys.argv[3] if len(sys.argv)==4 else None)
        print(json.dumps(data,indent=2))
        return 0
    p = argparse.ArgumentParser()
    p.add_argument('mode', choices=['inspect', 'tilt', 'prepare', 'view', 'forward', 'reverse', 'green', 'pick', 'arrive', 'photo04'])
    p.add_argument('goal', nargs='?')
    p.add_argument('--start')
    p.add_argument('--via')
    p.add_argument('--j02-memory', action='store_true')
    p.add_argument('--map-route', action='store_true')
    p.add_argument('--visit', action='store_true')
    p.add_argument('--near-stop', action='store_true')
    p.add_argument('--resume-e6',action='store_true')
    p.add_argument('--resume-e11',action='store_true')
    p.add_argument('--resume-fork',action='store_true')
    p.add_argument('--resume-blue',action='store_true')
    p.add_argument('--resume-pink',action='store_true')
    p.add_argument('--resume-yellow',action='store_true')
    p.add_argument('--resume-j02', action='store_true')
    extra = p.add_mutually_exclusive_group()
    extra.add_argument('--n04-visual', action='store_true')
    extra.add_argument('--n04-extra150', dest='n04_mm', action='store_const', const=150)
    extra.add_argument('--n04-extra270', dest='n04_mm', action='store_const', const=270)
    p.add_argument('--then', choices=['N06'], help='after parking at N05, exit via N08 to N06')
    p.add_argument('--ctrl-mm', type=float, help='measured axle to control row at 758 ticks')
    options = p.parse_args(None if circuit is None else circuit.arguments())
    visit = options.visit
    if options.resume_yellow:
        require(visit and not options.resume_e6 and (options.start,options.via,options.goal)==('N08','N06','N06'),
                'N06 entry only')
    if options.resume_pink:
        require(visit and not options.resume_e11 and (options.start,options.via,options.goal)==('N02','N07','N07'),
                'N07 entry only')
    if options.resume_e11:
        require(visit and (options.start,options.via,options.goal)==('N02','N07','N07'),
                'E11 right curve to N07 only')
    if options.resume_blue:
        require(visit and (options.start,options.via,options.goal)==('N03','N02','N02'),
                'blue entry on E10 only')
    if options.resume_fork:
        require(visit and (options.start,options.via,options.goal) in
                (('N06','J06','N03'),('N01','J02','N04')), 'confirmed forward fork only')
    if options.resume_e6:
        require(visit and (options.start,options.via,options.goal)==('N08','N06','N06'),
                'E6 forward curve only')
    if options.near_stop:
        require(visit and (options.start,options.via,options.goal) in
                (('N05','N08','N08'),('N03','N02','N02')),'check near approach')
    if visit:
        require(options.mode=='arrive' and options.start and options.via and options.goal
                and not (options.resume_j02 or options.n04_visual or options.n04_mm or options.then),
                'visit requires one adjacent route')
        options.map_route = True
    if options.map_route and (options.mode != 'arrive' or not options.start or not options.via or options.resume_j02):
        p.error('--map-route requires arrive GOAL --start NODE --via NEXT at a patch')
    if options.resume_j02:
        options.j02_memory = True
        require(options.n04_visual, 'resume requires --n04-visual')
    if options.j02_memory and (options.mode, options.start, options.via, options.goal) != ('arrive','N01','J02','N04'):
        p.error('--j02-memory requires arrive N04 --start N01 --via J02')
    records = []
    if (options.n04_mm or options.n04_visual) and (options.mode, options.start, options.via, options.goal) != ('arrive','N01','J02','N04'):
        p.error('N04 extra travel requires arrive N04 --start N01 --via J02')
    mode = options.mode
    if mode == 'photo04':
        import cv2 as image_cv
        from agv.linecam import analyze as analyze_photo
        photo = image_cv.imread(options.goal or str(HERE / 'n05-camera.jpg'))
        require(photo is not None and photo.shape[:2] == (240,320), 'need original 320x240 camera image')
        cfg = explore.load_config(str(CONFIG), 'physical-2')
        an = analyze_photo(photo, cfg)
        score, stem = purple_evidence(an, cfg['patch'])
        print('N04 PHOTO old=%.3f corrected=%.3f threshold=%.3f stem=%s x=%s' %
              (an.patch_fracs.get('purple',0),score,cfg['patch']['on_frac'],
               stem,sum(stem[1])/2 if stem else None))
        return 0
    pick = mode == 'pick'
    arrive = mode == 'arrive'
    purple_leg = False
    orange_leg = False
    green_center = False
    chain = bool(options.then)
    if chain and not pick:
        p.error('--then requires pick N05')
    if (pick or arrive) and not options.goal:
        p.error('pick requires a destination, e.g. pick N05')
    if not (pick or arrive) and (options.goal or options.start or options.via):
        p.error('use pick or arrive')
    identity = Path(ID_FILE)
    require(identity.is_absolute() and identity.name == 'robot_id' and identity.is_file(),
            'AGV02_ID_FILE must point to the existing physical-2 robot_id file')
    require(robotcfg._read_id_file(ID_FILE) == 'physical-2' and
            robotcfg.robot_id(id_file=ID_FILE)[0] == 'physical-2', 'physical-2 identity required')
    data = CONFIG.read_bytes()
    cfg = json.loads(data.decode('utf-8'))
    target = dict(cfg['arm']['pre_drive_deg'])
    require(target == {'1': .4, '2': 12.3, '3': -3.4, '5': .4}, 'unexpected carry angles')
    # Keep the original carry profile intact. Only physical-2 camera tilt differs.
    target = {k: arm.raw_to_deg(v) for k, v in DRIVE_TICKS.items()}
    require(cfg['robot']['id'] == 'physical-2' and cfg['arm']['servo_angles'] is None,
            'unexpected profile')
    route = ['N08', 'N06', 'J06', 'J07', 'N03']
    reverse = mode == 'reverse'
    if reverse:
        route.reverse()
    if mode in ('forward', 'reverse'):
        print('Mainline test (not D08):', ' -> '.join(route), flush=True)
    e14_once=False
    graph = NavMap.load(str(MAP))
    if pick or arrive:
        import patch_plan as pp
        from agv.spur_start import SpurNavigator
        goal = pp.resolve(options.goal)
        start = pp.resolve(options.start or 'D08')
        if options.map_route:
            path = mapped_path(pp,start,pp.resolve(options.via),goal)
        else:
            path = pp.route_to(start, goal, pp.resolve(options.via) if options.via else None)
        require(len(path) >= 2 and path[-2] != 'D08', 'need a mainline approach to the target T')
        if visit:
            require(start in pp.patches and not set(path[1:-1]).intersection(pp.patches),
                    'visit only one colour segment')
            origin_color, goal_color = pp.patches[start][1], pp.patches[goal][1]
        dest = pp.nodes[goal]['spur']['node']
        entry = pp.edges[path[-2], goal][0]
        side = graph.spur_side_at(goal, graph.dir(entry))
        require(side in ('left','right') and graph.by_color.get(pp.patches[goal][1]) == goal,
                'unknown pickup T')
        # Dxx selects the mapped turn. Never drive to the end of the spur.
        green_center = arrive and path == ['D08','N08','N05']
        route = path + [dest] if pick or green_center else path
        ctrl = options.ctrl_mm
        if ctrl is None and path[:3] != ['D08','N08','N05']:
            ctrl = pp.cfg['green_trial']['ctrl_mm']
        options.ctrl_mm = pp.green_plan(TILT, ctrl)['ctrl_mm']
        length = cfg['patch']['length_mm_by_color'].get(pp.patches[goal][1], cfg['patch']['length_mm'])
        require(.4*options.ctrl_mm <= length/2 <= .9*options.ctrl_mm, 'invalid pickup geometry')
        plan = dict(route=route, center=goal, side=side, ctrl_mm=options.ctrl_mm,
                    patch_length_mm=length, park_at_turn=pick)
        if arrive:
            book = route_book(pp)
            plan.update(tilt_ticks=TILT, map_path_mm=round(sum(v[3] for v in pp.segments(path)),1))
            if visit:
                import survey02
                previous_x = None if options.near_stop else survey02.stopped_at(HERE,start,path[1])
                if circuit is not None:
                    require(path==circuit.path and not options.near_stop,'loop route mismatch')
                    if circuit.index:
                        previous_x=circuit.last_x
                extra_s=float(_profile.get('survey_extra_by_route_s',{}).get(
                        '>'.join(path) if not options.near_stop else start,_profile.get('survey_extra_s',0.)))
                require(0<=extra_s<=1.0,'check survey_extra_s')
                plan.update(survey=True, origin_color=origin_color, goal_color=goal_color,
                            survey_extra_s=extra_s,light_correction=survey02.LIGHT_VERSION)
                print('AUTO LIGHT',survey02.LIGHT_VERSION,'width',survey02.TAPE_MIN,survey02.TAPE_MAX,flush=True)
                if path in (['N01','J02','J07','N03'],['N06','J06','J03','N04']):
                    plan.update(inner_edge=pp.edges[path[1],path[2]][0],branch=path[1]+' right')
                    if plan['inner_edge']=='E14':
                        tune=_profile['E14']
                        require(0<tune['min_track']<=.15 and .3<=tune['outer_limit']<=.5
                                and 0<tune['no_progress_s']<=1.5,'check E14 limits')
                        plan['E14']=tune
                        require(230<=tune['pivot_from_px']<=260 and 160<=tune['aligned_px']<=175,'check E14 steering')
                        require(.10<=tune['curve_min']<=.13 and .20<=tune['curve_base']<=.24
                                and .35<=tune['curve_max']<=.41 and 0<tune['heading_gain']<=.004,'check E14 curve')
                        print('E14 CURVE',tune['curve_base'],flush=True)
                        plan.update(pivot_limit_s=survey02.E11Motors.limit_s,pivot_from_px=tune['pivot_from_px'],
                                    aligned_px=tune['aligned_px'])
                        print('E14 ONE RIGHT PIVOT <= 1.90s, target x',plan['aligned_px'],flush=True)
                        if circuit is None:
                            previous_x=survey02.stopped_at(HERE,start,path[1],placed_e14=True)
                            print('E14: confirm N06 CENTER facing red, right at J06 -> J03 -> purple N04',flush=True)
                        plan.update(origin_placement='N06 center facing J06' if circuit is None else 'verified N06 stop',
                                    reference_x=previous_x)
                        # 164905의 1.1초 타이머는 0.075초 만에 보호 정지했다.
                        # 해당 정차 장면을 새 기준으로 삼고 이 경로에서만 한 번 더 따라간다.
                        ref14=survey02.e14_reference(HERE)
                        e14_once=True
                        extra_s=ref14['seconds']
                        plan.update(e14_once=ref14,survey_extra_s=extra_s)
                        print('E14 N04 T5 +1.50s once at purple reference, no other extra',flush=True)
                if not e14_once:
                    print('PATCH EXTRA %.2fs after confirmed clear, line following only'%extra_s,flush=True)
                if options.resume_yellow:
                    stopped,ref_yellow,spent=survey02.yellow_stop(HERE)
                    require(0<spent<plan['map_path_mm']*3.5,'check N06 distance')
                    plan.update(resume=True,resume_from=stopped,spent_odo=spent,yellow_entry=True)
                    print('N06 entry: visible mainline above left T',flush=True)
                if options.resume_pink:
                    stopped,ref_pink,spent=survey02.pink_stop(HERE)
                    require(0<spent<3.5*plan['map_path_mm'],'check E11 distance')
                    plan.update(resume=True,resume_from=stopped,spent_odo=spent,pink_entry=True)
                    print('N07 pink entry: follow stripe, no pivot',flush=True)
                if options.resume_e11:
                    stopped,ref_e11,spent=survey02.e11_stop(HERE)
                    require(0<spent<plan['map_path_mm']*3.5,'check E11 distance')
                    plan.update(resume=True,resume_from=stopped,spent_odo=spent,
                                right_pivot_limit_s=survey02.E11Motors.limit_s)
                    print('E11: right pivot up to 1.9s, then N07 only if aligned',flush=True)
                if options.resume_blue:
                    stopped,spent=survey02.blue_stop(HERE)
                    plan.update(resume=True,resume_from=stopped,spent_odo=spent)
                    print('E10 -> N02 blue entry, straight only',flush=True)
                if options.resume_fork:
                    stopped,ref_main,spent=survey02.split_stop(HERE,path)
                    plan.update(resume=True,resume_from=stopped,spent_odo=spent)
                    print('RESUME',path[1],'left straight ->',goal,'from',stopped,flush=True)
                if options.resume_e6:
                    stopped,ref_lower,spent=survey02.e6_last(HERE)
                    require(0<spent<plan['map_path_mm']*3.5,'check E6 distance')
                    plan.update(resume=True,resume_from=stopped,spent_odo=spent)
                    print('E6 right curve -> N06 only. Confirm current pose on stopped line.',flush=True)
                if options.near_stop:
                    plan.update(near_stop=start)
                    print(start,'only: follow to',origin_color,'exit, STOP. No restart.',flush=True)
                elif circuit is not None:
                    print('VISIT',start,'->',goal,'|', 'FINAL STOP' if circuit.index+1==len(circuit.paths)
                          else 'AUTO RESTART after 3s and live checks',flush=True)
                else:
                    print('VISIT', start, origin_color, '->', goal, goal_color, '| stop and confirm, no auto restart')
            plan.update(center_only=True, stop_offset_mm=0 if green_center else length/2)
            # N01 초입 → N04: 반대 방향의 N05 정차 거리 보정은 적용하지 않는다.
            orange_leg = path == ['N01','J02','J03','N04']
            if orange_leg:
                if options.j02_memory:
                    source, records = j02_reference(book)
                    require(plan['ctrl_mm'] == 125 and TILT == 758, 'J02 reference geometry mismatch')
                    plan.update(j02_reference=source, j02_samples=len(records), tilt_ticks=TILT,
                                j02_seconds=sum(r[5] for r in records))
                    print('J02 MEMORY', source, len(records), 'frames | left E2 -> J03', flush=True)
                    if options.resume_j02:
                        plan.update(start_position='J02-left-pair', resume=True)
                        print('RESUME J02 left lane -> J03 -> N04. Do not start on orange.', flush=True)
                require(pp.nodes['J02']['branches']['left'] == pp.edges['J02','J03'][0],
                        'check J02 mainline')
                plan.update(start_patch=None if options.resume_j02 else 'orange',
                            start_position='J02-left-pair' if options.resume_j02 else 'entry', branch='J02 left')
                if options.n04_visual:
                    plan.update(first_stop_s=1., exit_frames=3, exit_frac=.005,
                                visual_timeout_s=3.5, visual_limit_mm=450)
                    print('N04 visual: purple confirmed -> stop 1s -> auto restart until purple clears', flush=True)
                if options.n04_mm:
                    # 2호기 N01 출발, 기존 150 설정에서 보라 중앙까지 실측 약 120 mm 남음.
                    # 270은 다음 시험의 명령 적분 목표다. 실거리 환산율이나 다른 패치에 적용하지 않는다.
                    plan.update(extra_follow_mm=options.n04_mm, first_stop_s=1.0)
                    if options.n04_mm == 270:
                        plan.update(previous_target_mm=150, previous_gap_mm=120)
                    print('N04: first stop 1s, automatic restart for estimated %d mm (2s limit)' % options.n04_mm, flush=True)
                if not options.resume_j02:
                    print('N01 entry -> J02 left -> J03 -> N04, stop offset %.1f mm' % plan['stop_offset_mm'])
            purple_leg = (not visit and path == PURPLE['route'] and goal == 'N04'
                          and _profile['robot'] == 'physical-2' and TILT == _profile['tilt_ticks'])
            if purple_leg and options.ctrl_mm == PURPLE['ctrl_mm']:
                # 2호기 선 소실 당시 현장 잔여 거리 약 100mm, 계획 잔여 거리 33.7mm.
                # 차이 66.3mm를 5mm 단위로 반올림한 초기 추정값이며 실차 검증 전이다.
                # 패치 절반 길이 75mm에 한 번만 더한다. 선을 놓친 뒤 강제로 더 가는 거리가 아니다.
                # 역방향, 타 색상, 1호기에 복사하지 않는다. 실측 후 patches02.json에서 조정한다.
                correction = PURPLE['correction_mm']
                require(abs(correction) <= length/2, 'check purple correction')
                # 저채도 검출 적용 후 패치 이벤트가 577.9 → 476.9mm로 앞당겨졌다.
                # 621.2mm에서 실제 약 100mm 부족. 동일 출발 위치에서만 쓸 시험값.
                # odo는 궤도 명령 적분값이며 실제 거리와 다를 수 있다.
                early = PURPLE['early_detection_mm']
                limit = PURPLE['max_odo_mm']
                # 653.3 → 약 735 odo에서 잔여 거리가 약 95 → 45mm로 감소.
                # 같은 출발 자세를 가정한 시험값: 45 * (735-653.3) / 50 ≈ 74 odo.
                trim = PURPLE['center_trim_mm']
                guard = PURPLE['verified_approach_from_mm']
                # N05 중앙 출발 재시험 후 기존 50mm에 40mm 추가. 누적 목표 90mm.
                # 2호기 현장 추정 비율(약 82 odo / 50mm)이며 엔코더 실측이 아니다.
                extra = PURPLE['extra_travel_mm']
                scale = PURPLE['odo_per_actual_mm_estimate']
                require(0 <= extra <= 90 and 0 < scale <= 1.6, 'check N04 travel calibration')
                extra_odo = extra * scale
                require(0 <= early <= 100 and 0 <= trim <= 75 and 0 < guard <= 735
                        and guard < limit <= guard+90+extra_odo, 'check N04 arrival limits')
                plan.update(stop_offset_mm=length/2 + correction + early + trim + extra_odo,
                            correction_mm=correction, extra_travel_mm=extra, extra_odo_mm=extra_odo,
                            center_trim_mm=trim, verified_approach_from_mm=guard,
                            early_detection_mm=early, max_odo_mm=limit, tilt_ticks=TILT)
                print('N05 -> N04 stop offset %.1f mm, odo limit %.1f mm' %
                      (plan['stop_offset_mm'],limit))
        if (pick or green_center) and path == ['D08','N08','N05']:
            plan.update(edge_fit='N05-green-v1', tilt_ticks=TILT)
        if chain:
            require(path == ['D08','N08','N05'] and dest == 'D05' and side == 'right',
                    'chain starts at D08 toward N08 and parks at N05 first')
            onward = pp.route_to(goal, options.then, 'N08') + [pp.nodes[options.then]['spur']['node']]
            require(onward == ['N05','N08','N06','D06'] and
                    graph.spur_side_at('N06', graph.dir(pp.edges['N08','N06'][0])) == 'left',
                    'unexpected N06 route')
            graph.route_edges(onward)
            plan.update(onward=onward, wait_s=3, leg_timeout_s=30)
        if start == 'D08':
            nav = SpurNavigator(graph, start=start)
        else:
            reverse = graph.dir(pp.edges[path[0], path[1]][0]) == 'r'
            nav = Navigator(graph, start=path[0] if orange_leg or visit else path[1], start_dir='r' if reverse else 'f')
        if arrive and options.near_stop:
            print(start,'approach only. Stop on disappearance of',origin_color,flush=True)
        elif arrive:
            print('ARRIVE', ' -> '.join(path), 'stop on patch, no shelf turn', flush=True)
        else:
            print('PICK', ' -> '.join(path), 'center then turn', side, 'toward', dest,
                  'and stop. No gripper motion.', flush=True)
        if chain:
            print('After verified N05 parking: wait 3s, turn right, pass N08, turn left at N06 and park.', flush=True)
    elif mode == 'green':
        from agv.spur_start import SpurNavigator
        from patch_plan import green_plan
        plan = green_plan(TILT, options.ctrl_mm)
        route = plan['route']
        options.ctrl_mm = plan['ctrl_mm']
        nav = SpurNavigator(graph, start='D08')
        print('D08 -> N08 -> right -> N05 green', plan, flush=True)
    else:
        nav = Navigator(graph, start=route[1], start_dir='r' if reverse else 'f')
    nav.set_route(route)
    if mode == 'green':
        require(nav.departure.edge == 'E5~r' and nav.departure.side == 'right',
                'unexpected D08 exit')
    with teach_shelf.read_bus() as bus:
        before = teach_shelf.capture(*bus)
        print('NOW', before['degrees'], 'torque', before['torque'], 'TARGET', target)
        if mode == 'inspect':
            print('Axis 5 ticks:', before['ticks']['5'])
            return 0
        require(target and set(target) == set(arm.ARM_IDS), 'missing approved pose')
        require(all(-90 <= v <= 90 for v in target.values()), 'invalid preset')
        if mode == 'view':
            check_tilt(*bus, preview=True)
            require(arm.pose_diff(before['degrees'], target) <= arm.POSE_TOL_DEG,
                    'check pose before viewing')
            out = ROOT / 'data' / 'runs' / time.strftime('%Y%m%d-%H%M%S-view')
            result = explore.main(['--robot','physical-2','--config',str(CONFIG),
                                   '--mode','passive','--no-arm','--max-time','5',
                                   '--debug-every','10','--out',str(out)])
            shots = sorted((out / 'debug').glob('*.jpg'))
            if shots:
                print('IMAGE', shots[-1])
            return result
        # Restrict automatic restoration to the observed physical-2 setup area.
        bounds = {'1':(-8,4), '2':(9,16), '3':(-26,0), '5':(-3,target['5']+arm.POSE_TOL_DEG)}
        require(all(lo <= before['degrees'][k] <= hi for k,(lo,hi) in bounds.items()),
                'outside local alignment range; check arm path')
        if abs(before['ticks']['5'] - TILT) > 14:
            require(mode == 'tilt', 'use tilt first for a large camera move')
            require(all(abs(before['degrees'][k]-target[k]) <= arm.POSE_TOL_DEG
                        for k in ('1','2','3')), 'check arm clearance at carry pose')
        if circuit is not None and circuit.index:
            # 같은 순회에서 정상 정차한 직후에는 팔을 다시 움직이지 않는다.
            require(circuit.authorized and circuit.path==path and circuit.last_x is not None,
                    'loop permission or stop evidence missing')
            rows=teach_shelf.read_positions(*bus)
            check_tilt(*bus)
            for k,v in DRIVE_TICKS.items():
                row=rows[int(k)]
                require(not row['moving'] and row['torque']==1 and row['goal']==v and
                        abs(arm.raw_to_deg(row['position'])-target[k])<=arm.POSE_TOL_DEG,
                        'drive pose changed at stop: '+k)
        else:
            token = {'tilt':str(TILT), 'prepare':'POSE', 'pick':'PICK', 'arrive':'ARRIVE'}.get(mode, route[0])
            if circuit is not None:
                token=circuit.name.upper()
            print('Camera only. Keep camera path clear.' if mode == 'tilt' else
                  'Arm moves first. Empty vehicle, camera secured, arm path and track clear, emergency stop ready.')
            require(sys.stdin.isatty(), 'interactive terminal required')
            print('D08 -> N05 green. Press Enter to start: ' if mode == 'green' else
                  'Type %s: ' % token, end='', flush=True)
            reply = sys.stdin.buffer.readline(32)
            expected = b'' if mode == 'green' else token.encode('ascii')
            answer = reply.rstrip(b'\r\n')
            if mode in ('arrive', 'pick'):
                answer = answer.strip(b' \t')
                if answer.startswith(b'\x1b[200~') and answer.endswith(b'\x1b[201~'):
                    answer = answer[6:-6].strip(b' \t')
            require(answer == expected and reply.endswith(b'\n'),
                    'confirmation rejected before motion; expected %s, received %d bytes' %
                    (token if expected else 'Enter', len(answer)))
            print('Confirmation accepted', flush=True)
            if mode == 'tilt':
                prepare(*bus, target, before, camera_only=True)
                return 0
            prepare(*bus, target, before)
            if circuit is not None:
                circuit.authorized=True
        require(CONFIG.read_bytes() == data, 'profile changed')
    if mode == 'prepare':
        return 0
    args = ['--robot', 'physical-2', '--config', str(CONFIG), '--mode', 'goto',
            '--map', str(MAP), '--route', ','.join(route), '--start', route[0] if route[0]=='D08' or orange_leg or visit else route[1],
            '--no-arm', '--max-time', '63' if chain else '30', '--enable-motors']
    if chain:
        args.extend(['--then', onward[-1], '--wait', str(plan['wait_s'])])
    if mode == 'green':
        args.extend(['--stop-offset', str(plan['stop_mm'])])
    if arrive and not green_center:
        args.extend(['--stop-offset', str(plan['stop_offset_mm'])])
    if mode == 'green' or pick or arrive:
        from agv.linecam import TeeTracker, PatchTracker

        class PurpleTracker(PatchTracker):
            def update(self, an, expected=None):
                if visit and path==['N03','N02'] and self.active in (None,'blue'):
                    survey02.blue_evidence(an,self.active=='blue')
                # 한 장만 보고 도착 처리하지 않는다. 원본의 연속 감지 조건을 유지한다.
                if not visit or 'purple' in (origin_color,goal_color):
                    score, an.n04_stem = purple_evidence(an, self.c, visit)
                    an.patch_fracs['purple'] = score
                return super().update(an, expected)
        if (pick or green_center) and path == ['D08','N08','N05']:
            import copy
            import numpy as np
            import cv2 as cv
            from agv import tee_approach

            original_axle = tee_approach.AxleApproach
            class GreenAxle(original_axle):
                # Estimate the far edge at the stem, using real pixels on both
                # sides. Keep the native progress, crossing and travel checks.
                def update(self, an, odo, dt, x):
                    if self.bands == self.patch['colors']['green'] and an.hsv is not None:
                        offsets = np.array([-1.51,-1.18,-.85,.85,1.18,1.51])*self.width
                        ys = [tee_approach._shoulder(an, x+d, max(2,int(.12*self.width)),
                                                    self.bands, self.patch) for d in offsets]
                        if None not in ys and abs(np.median(ys[:3])-np.median(ys[3:])) >= .16*an.h:
                            # The outermost sample can touch the corner of the patch.
                            dx, y = offsets[1:5], np.asarray(ys[1:5])
                            slope = float(dx.dot(y)/dx.dot(dx))
                            residual = np.max(np.abs(y-y.mean()-slope*dx))
                            if (-.88 <= slope < 0 and residual <= .04*an.h
                                    and abs(ys[0]-y[0]) <= .10*an.h
                                    and abs(ys[5]-y[-1]) <= .10*an.h):
                                view = copy.copy(an)
                                matrix = np.float32([[1,0,0],[-slope,1,slope*x]])
                                view.hsv = cv.warpAffine(an.hsv, matrix, (an.w,an.h),
                                                         flags=cv.INTER_NEAREST)
                                an = view
                                if not getattr(self, 'fit_logged', False):
                                    print('N05_EDGE slope=%.3f residual=%.1f' % (slope,residual), flush=True)
                                    self.fit_logged = True
                    return super().update(an, odo, dt, x)


        class N05Tracker(TeeTracker):
            # E5 reverse: the right arm sweeps down obliquely. Keep the
            # original tracker first and require a moving, connected junction.
            def __init__(self, cfg, runner):
                super().__init__(cfg)
                self.runner = runner
                self.history = deque(maxlen=9)

            def update(self, an, tracked_x, lw, expected_side=None, confirmed_patch=None):
                result = super().update(an, tracked_x, lw, expected_side, confirmed_patch)
                r = self.runner
                if (result or not self.armed or r.second_leg or expected_side != 'right'
                        or confirmed_patch != 'green' or not r.ex.mapped_spur_visit('green')
                        or r.choice or r.crossing or r.v_plan or r.pending or r.junc.in_split
                        or an.dropped_sides or an.patch_fracs.get('green', 0) < .30
                        or tracked_x is None or not lw or not 0.10*an.w <= lw <= .21*an.w
                        or an.ctrl_idx < 3 or an.ctrl_idx+3 >= len(an.raw_all)):
                    self.history.clear()
                    return result
                spans = []
                for row in an.raw_all[an.ctrl_idx-3:an.ctrl_idx+4]:
                    if not row or row[0][0] <= 1 or row[-1][1] >= an.w-2:
                        self.history.clear()
                        return None
                    spans.append(row[0])
                left = spans[3][0]
                if (not left <= tracked_x <= spans[3][1]
                        or any(abs(a-left) > .42*lw for a,b in spans)
                        or any(abs(a-c) > .24*lw for (a,b),(c,d) in zip(spans,spans[1:]))):
                    self.history.clear()
                    return None
                widths = [(b-a+1)/lw for a,b in spans]
                upper = (widths[1] >= 1.60 and widths[2] >= 1.35
                         and .65 <= widths[3] <= 1.20 and .7 <= widths[6] <= 1.28)
                center = (.60 <= widths[0] <= 1.20 and 1.50 <= widths[3] <= 2.6
                          and 1.60 <= widths[4] <= 2.8 and .7 <= widths[6] <= 1.48)
                h = self.history
                if h and (not 0 < r.t-h[-1][0] < .15 or abs(left-h[-1][2]) > .32*lw):
                    h.clear()
                h.append((r.t,r.odo,left,upper,center))
                if len(h) < 4 or not (center and h[-2][4]):
                    return None
                if not any(h[j][3] and h[j+1][3] and r.t-h[j][0] <= .65
                           and 0 < r.odo-h[j][1] < r.ctrl_ahead for j in range(len(h)-3)):
                    return None
                self.last = dict(n05_sweep=True, stem_x=left+.5*lw, stem_width_px=lw)
                self.armed, self._off, self._n = False, 0, 0
                h.clear()
                return dict(type='tee', side='right')

        # The stock CLI selects SpurNavigator only in server mode. Bind it
        # locally for this single offline goto process, preserving the Git tree.
        class GreenRunner(explore.ExploreRunner):
            def __init__(self, cfg, *a, **kw):
                if visit and 'N07' in path:
                    survey02.pink_config(cfg)
                cfg['geom']['ctrl_ahead_mm'] = options.ctrl_mm
                # Do not add the previous camera's 260 mm offset to N05.
                cfg['geom']['patch_ahead_mm'] = 0.0
                if arrive:
                    cfg['geom']['patch_ahead_mm'] = options.ctrl_mm
                if pick or green_center:
                    cfg['geom'].update(patch_ahead_mm=options.ctrl_mm,
                                       tee_patch_length_mm=plan['patch_length_mm'])
                    cfg['recover']['park_at_turn'] = True
                self.green_at = None
                cfg['follow']['lost_timeout_s'] = 1.0
                cfg['follow']['search_timeout_s'] = 2.0
                super().__init__(cfg, *a, **kw)
                self.check_launch = purple_leg or orange_leg or visit
                self.align_e11=options.resume_e11
                self.e11_braking=False
                self.n04_resume = None
                self.near_time = None
                self.visit_tail = None
                self.extra_stop = None
                self.clear_count = 0
                self.green_clear = 0
                self.green_low = False
                self.purple_tail = deque(maxlen=8)
                self.tail_since = None
                self.near_streak = 0
                self.near_verified = False
                if self.check_launch:
                    self.patch = PurpleTracker(cfg)
                    if options.resume_fork:
                        # 이전 운행이 좌측을 선택한 뒤 오른쪽 갈래가 조향 줄 밖으로 빠졌다.
                        # 출발색과 분기 이력을 복원한다. 이전 출력은 재생하지 않는다.
                        require(survey_ready and after_patch,'fork camera not verified')
                        self.ex.on_patch(origin_color,-spent)
                        require(self.ex.expected_fork()==(0,pp.edges[path[0],path[1]][0],path[1],'left')
                                and self.ex.choose_split(0.)=='left','fork direction unconfirmed')
                        self.ex.on_split('left',0.)
                        loc=self.ex.where() or {}
                        require(loc.get('known') and loc.get('last_node')==path[1] and
                                loc.get('next_node')==path[2] and not self.ex.relocalized,'fork location unconfirmed')
                        self.log.log('note',self._odo(),msg='fork_resume',node=path[1],source=stopped)
                    elif visit and not orange_leg:
                        require(survey_ready, 'survey camera not verified')
                        self.ex.on_patch(origin_color, self.odo)
                        loc = self.ex.where() or {}
                        require(loc.get('known') and loc.get('last_node')==route[0] and
                                loc.get('next_node')==route[1] and not self.ex.relocalized,
                                'survey origin or direction unresolved')
                        if plan.get('inner_edge'):
                            require(self.ex.expected_fork()==(0,pp.edges[path[0],path[1]][0],path[1],'right'),
                                    'inner fork direction unconfirmed')
                        self.patch.seed(None if after_patch else origin_color)
                        self.follow.prev_err = None
                        self.log.log('note',self._odo(),msg='survey_origin',node=route[0],color=origin_color,
                                     source='loop_stop+line' if circuit is not None and circuit.index and after_patch else
                                     'N06_placed+line' if plan.get('inner_edge')=='E14' and after_patch else
                                     'N07_entry' if options.resume_pink else 'E11_resume' if options.resume_e11 else 'N02_entry' if options.resume_blue else 'E6_resume' if options.resume_e6 else 'field+line' if after_patch else 'camera')
                    if orange_leg and not options.resume_fork:
                        # N01 초입 3장 확인 후에만 현재 노드를 등록한다. seed만 하면
                        # 위치가 미확정으로 남아 J02의 지도 기반 두 선 추적이 꺼진다.
                        require(orange_confirmed, 'N01 camera confirmation missing')
                        self.ex.on_patch('orange', self.odo)
                        fork = self.ex.expected_fork()
                        require(fork == (0,'E1','J02','left') and not self.ex.relocalized,
                                'N01 -> J02 fork unavailable')
                        if options.resume_j02:
                            # N01은 이미 지난 노드다. 정지 중 재관측한 두 선으로 분기 상태를 복원한다.
                            for seen in resume_views:
                                self.junc._pair_motion(seen, seen.rows[seen.ctrl_idx][1])
                            require(len(self.junc._history) == self.junc.c['confirm_frames'], 'J02 arms not stable')
                            self.junc._start_pair(True, self.junc.lw_or(resume_views[-1]))
                            self.split_onset = (self.t, self.odo)
                            self._decide_split(self.split_onset)
                            require(self.choice == 'left' and self.junc.last_onset.get('route_side') == 'left',
                                    'J02 route not confirmed')
                            print('J02 confirmed | left E2 -> J03', flush=True)
                        else:
                            print('N01 confirmed | J02 left E2 -> J03', flush=True)
                            self.patch.seed(None if visit and after_patch else 'orange')
                            if visit:
                                self.log.log('note',self._odo(),msg='survey_origin',node='N01',color='orange',
                                             source='field+line' if after_patch else 'camera')
                        if records:
                            original_steering = self._route_fork.steering
                            def guided(an, side, main=None):
                                view = original_steering(an, side, main)
                                if (side != 'left' or not main or not main.in_split or self.crossing
                                        or main.remaining == 'right' or self.v_plan or self._stop_req
                                        or (main.last_onset or {}).get('route_side') != 'left'
                                        or (self.ex.where() or {}).get('edge') != 'E1'
                                        or self.ex.relocalized or self.patch.active or view.branch != ('left', None)
                                        or max(an.patch_fracs.values(), default=0.) >= cfg['patch']['off_frac']):
                                    return view
                                hit = j02_match(an, self.follow.last_x, records)
                                # 조명 보정 때문에 오른쪽 가장자리 띠가 잘린 경우 원시 검출 행도 대조한다.
                                if hit is None and self.last_an is not an:
                                    hit = j02_match(self.last_an, self.follow.last_x, records)
                                if hit is None:
                                    live = resume_pair(self.last_an, records)
                                    if live is not None and self.follow.last_x is not None and abs(live-self.follow.last_x) <= 16:
                                        ref = min(records, key=lambda r: abs(r[1]-live))
                                        hit = (self.last_an.ctrl_idx, live, ref[0])
                                if hit is not None:
                                    i,x,frame = hit
                                    view.ctrl_idx = i
                                    view.branch = ('left', x)
                                    self.log.log('note', self._odo(), msg='J02_memory_match',
                                                 reference_frame=frame, live_x=x)
                                return view
                            self._route_fork.steering = guided
                    self.follow.reacquire()
                    if (options.resume_e6 or options.resume_fork or options.resume_pink or options.resume_yellow or options.resume_blue
                            or (visit and after_patch and path==['N05','N08'])):
                        self.follow.last_x=stable[-1]
                    if visit and plan.get('inner_edge')=='E14':
                        if e14_once:
                            self.count14=0
                            self.stripe14=None
                        self.fork_progress=None
                        self.turn14='ready'
                        follow_command=self.follow.command
                        def command14(x,w,dt):
                            # 원본 분기 추적기가 현재 프레임에서 고른 오른쪽 선만 쓴다.
                            if (self.turn14=='done' and self.choice=='right' and self.junc.in_split and
                                    (self.ex.where() or {}).get('edge')=='E7' and not self.crossing):
                                if x is None or x>=292 or self.follow.uncertain or self.stall.stalled:
                                    self.stop('E14_curve_unconfirmed')
                                    return 0.,0.
                                left,right=follow_command(x,w,dt)
                                bias=tune['heading_gain']*survey02.right_bend(self.last_an,x)
                                add=max(0.,tune['curve_min']-(right-bias))
                                return min(tune['curve_max'],left+bias+add),right-bias+add
                            if self.turn14=='done' or (self.turn14=='ready' and
                                    (self.choice!='right' or not self.junc.in_split
                                     or x is None or x<plan['pivot_from_px'])):
                                return follow_command(x,w,dt)
                            motor=e11_motors[0]
                            if (motor.expired or not 0<dt<.2 or self.follow.uncertain or self.follow.missed
                                    or self.stall.stalled or self.ex.relocalized or self.patch.active or self.crossing
                                    or self._stop_req or self.v_plan or self.choice!='right' or not self.junc.in_split
                                    or (self.junc.last_onset or {}).get('route_side')!='right'
                                    or (self.ex.where() or {}).get('edge')!='E7' or x is None):
                                motor.stop()
                                self.stop('E14_alignment_unconfirmed')
                                return 0.,0.
                            if self.turn14=='ready':
                                sample=self._fork_view
                                idx=self._route_fork.pair_row(sample,self.junc)
                                if (idx is None or abs(sample.rows[idx][1][1]-x)>15 or x>282
                                        or min(sample.widths[idx])<18 or sample.rows[idx][1][0]+95>x):
                                    if x>270:
                                        self.stop('E14_pair_unconfirmed')
                                        return 0.,0.
                                    return follow_command(x,w,dt)
                                self.turn14='align'
                                self.turn_x=x
                                motor.armed=True
                                self.log.log('note',self._odo(),msg='E14_pivot',x=x)
                            if not -30<=x-self.turn_x<=15 or not 145<=x<=290:
                                motor.stop()
                                self.stop('E14_track_changed')
                                return 0.,0.
                            self.turn_x=x
                            if self.turn14=='align':
                                if x>plan['aligned_px']:
                                    speed=min(.22,self.rc['pivot_speed'])
                                    return speed,-speed
                                motor.stop()
                                self.turn14='brake'
                                self.follow.prev_err=None
                                return 0.,0.
                            if not motor.done or motor.expired or x>plan['aligned_px']+8:
                                motor.stop()
                                self.stop('E14_not_aligned')
                                return 0.,0.
                            self.turn14='done'
                            self.fork_progress=None
                            self.log.log('note',self._odo(),msg='E14_aligned',x=x)
                            return 0.,0.
                        self.follow.command=command14
                        measure_fork=self._route_fork.measure
                        def measure_right(an):
                            view=measure_fork(an)
                            if (self.choice=='right' and self.junc.in_split and not self.crossing
                                    and not (self.v_plan or self._stop_req or self.ex.relocalized or self.patch.active)
                                    and (self.junc.last_onset or {}).get('route_side')=='right'
                                    and (self.ex.where() or {}).get('next_node')=='J06'):
                                if survey02.inner_pair(an,self.follow.last_x) and self.junc.connected_pair(an,an.ctrl_idx):
                                    return an
                                return survey02.inner_right(view,self.follow.last_x)
                            return view
                        self._route_fork.measure=measure_right
                        steer_right=self._route_fork.steering
                        def right_exit(an,turn,junc=None):
                            view=steer_right(an,turn,junc)
                            if (turn=='right' and junc and junc.in_split and view.branch==('right',None)
                                    and (junc.last_onset or {}).get('route_side')=='right'
                                    and (self.ex.where() or {}).get('next_node')=='J06'
                                    and not (self.crossing or self.v_plan or self._stop_req or self.ex.relocalized
                                             or self.patch.active or self.stall.stalled)
                                    and survey02.inner_pair(self.last_an,self.follow.last_x)
                                    and junc.connected_pair(self.last_an,self.last_an.ctrl_idx)):
                                view=steer_right(self.last_an,turn,junc)
                            return view
                        self._route_fork.steering=right_exit
                    if (visit and not (options.resume_fork or options.resume_e6 or plan.get('inner_edge'))
                            and path[1] in ('J06','J02')):
                        steer_fork=self._route_fork.steering
                        def straight_exit(an,turn,junc=None):
                            view=steer_fork(an,turn,junc)
                            if (turn=='left' and junc and junc.in_split and not self.crossing
                                    and not (self.v_plan or self._stop_req or self.ex.relocalized or self.patch.active)
                                    and (junc.last_onset or {}).get('route_side')=='left'
                                    and (self.ex.where() or {}).get('next_node')==path[1]
                                    and view.branch==('left',None)):
                                x=survey02.split_start(self.last_an,self.follow.last_x)
                                if x is not None:
                                    view.branch=('left',x)
                            return view
                        self._route_fork.steering=straight_exit
                if options.resume_j02:
                    self.follow.last_x = resume_pair(resume_views[-1], records)
                self.second_leg = False
                self.leg_start = None
                self.verified_turn = None
                if (pick or green_center) and path == ['D08','N08','N05']:
                    self.tee = N05Tracker(cfg, self)

            def resume(self):
                if not chain:
                    return super().resume()
                require(not self.second_leg and self.verified_turn == 'D05'
                        and self.hold_reason == 'nav_hold' and self.ex.at_node == 'D05'
                        and (self._parked or {}).get('at_turn') and self.ex.final == 'D06'
                        and not self.ex.relocalized, 'N05 parking not confirmed')
                self.ex.set_route(onward)
                self.second_leg = True
                self.verified_turn = None
                self.leg_start = time.monotonic()
                require(super().resume() and self.state == 'pivot'
                        and self._piv.get('kind') == 'spur_out' and self._piv['side'] == 'right',
                        'N05 exit not confirmed')
                print('PICK_EXIT N05 right -> N08 -> N06', flush=True)
                return True

            def _finish_park(self, k):
                if not pick:
                    return super()._finish_park(k)
                node = 'D06' if self.second_leg else dest
                turn = 'left' if self.second_leg else side
                require(k.get('at_turn') and k['side'] == turn and k['res']['node'] == node
                        and self.verified_turn == node and not self.ex.relocalized,
                        'pickup turn not verified')
                pair = super()._finish_park(k)
                require(self.ex.at_node == node and (self._parked or {}).get('at_turn'),
                        'parking not confirmed')
                print('PICK_ALIGNED', 'N06' if self.second_leg else goal, turn, flush=True)
                return pair

            def _ev(self, type_, when, ahead, **fields):
                # The stop sample measures travel AFTER green confirmation.
                if mode == 'green' and type_ == 'patch' and fields.get('color') == 'green':
                    when = (self.t, self.odo)
                return super()._ev(type_, when, ahead, **fields)

            def _approaching_spur(self):
                # 원본의 저속 접근 제한과 거리 적분을 함께 사용한다.
                return getattr(self, 'near_verified', False) or super()._approaching_spur()

            def _do_stop(self, req):
                if e14_once and req.get('reason')=='nav_arrived' and not self.extra_stop:
                    self.stop('E14_N04_reference_unconfirmed')
                    return
                if visit and self.extra_stop and req.get('reason')=='nav_arrived':
                    self.stop('survey_extra_distance_limit')
                    return
                if (options.n04_visual and req.get('node') == 'N04'
                        and req.get('reason') == 'nav_arrived'):
                    self.stop('N04_visual_limit')
                    return
                return super()._do_stop(req)

            def _steering_visit(self):
                # 도착 대기 중에도 같은 지도 방향의 본선을 추적한다. T자 선반 쪽으로 꺾지 않는다.
                if visit and not options.near_stop:
                    req = self._stop_req or {}
                    if (req.get('reason')=='nav_arrived' and req.get('node')==goal and not req.get('hold')
                            and self.state=='follow' and not (self.choice or self.crossing or self.v_plan
                            or self.junc.in_split or self.ex.relocalized)):
                        loc = self.ex.where() or {}
                        if loc.get('known') and loc.get('last_node')==goal and loc.get('edge'):
                            if self.patch.active == goal_color:
                                return (goal,loc['edge'],side),False
                            if self.patch.active is None and self._through_visit and self.follow.track.side:
                                return self._through_visit,True
                return super()._steering_visit()

            def _drive(self, an, dt):
                req = self._stop_req or {}
                old = self.follow.last_x
                # 경로와 색은 원본 분석으로 확정한다. 선을 잃기 전, 매 조향 프레임에서
                # 명암 보정본을 계산한다. 갈림길에서 원본 두 갈래를 합치지 않는다.
                if (visit and self.state=='follow' and 0<dt<.2 and not
                        (self.choice or self.junc.in_split or self.v_plan or self.crossing
                         or self.ex.relocalized or self.stall.stalled or self.follow.missed
                         or self.lost_s or self.search_side or req.get('hold'))):
                    loc=self.ex.where() or {}
                    merge=(plan.get('inner_edge')=='E14' and self.turn14=='done'
                           and not req and self.patch.active is None and loc.get('known')
                           and loc.get('edge') in ('E14','E3'))
                    view=survey02.light_view(an,old,self.junc.lw,merge)
                    if view is not an:
                        self.light_info=view.light
                        an=view
                    # N05에서 이미 보이는 E5 곡선에 다음 구간과 동일한 6줄 실측을
                    # 적용한다. 유효한 조향점이 가까운 줄에서도 이어질 때만 사용한다.
                    if (path==['N04','N05'] and self.extra_stop and old is not None
                            and loc.get('known') and loc.get('last_node')=='N05' and loc.get('edge')=='E5'
                            and self.patch.active is None and req.get('node')=='N05'
                            and req.get('reason')=='nav_arrived' and 195<=old<=220):
                        bend=survey02.e6_view(an)
                        if bend is not None:
                            x=bend.rows[bend.ctrl_idx][1][0]
                            if abs(x-old)<=12 and abs(bend.rows[10][1][0]-x)<=12:
                                an=bend
                                self.junc.lw=an.widths[an.ctrl_idx][0]
                                self.light_info=dict(method='E5_two_edges',x=x,width=self.junc.lw,rows=6)
                if (visit and plan.get('inner_edge')=='E14' and self.patch.active=='purple'
                        and req.get('reason')=='nav_arrived' and req.get('node')=='N04'
                        and not (req.get('hold') or self.ex.relocalized or self.junc.in_split
                                 or self.choice or self.crossing or self.v_plan or self.stall.stalled)
                        and self.state=='follow' and (self.ex.where() or {}).get('last_node')=='N04'):
                    an=survey02.e14_purple_view(an,old)
                if e14_once and self.visit_tail is not None:
                    loc=self.ex.where() or {}
                    if (not 0<dt<.2 or not loc.get('known') or loc.get('last_node')!='N04'
                            or loc.get('edge')!='E4' or self.ex.relocalized or self.state!='follow'
                            or self.choice or self.junc.in_split or self.crossing or self.v_plan
                            or self.stall.stalled or self.follow.missed or self.follow.uncertain
                            or self.patch.active not in (None,'purple') or self.lost_s or self.search_side
                            or req.get('node')!='N04' or req.get('reason')!='nav_arrived' or req.get('hold')
                            or an.hsv is None or an.hsv[:,:,2].mean()<45):
                        self.stop('E14_N04_route_unconfirmed')
                        return 0.,0.
                    self.stripe14=survey02.e14_stripe(an,old,ref14)
                    if self.stripe14 or self.extra_stop:
                        # 본선 폭을 실제로 측정한 프레임에서만 최소 폭을 보정한다.
                        # 원본 분기 검출과 선 소실 정지는 그대로 둔다.
                        original=self.follow.c
                        width=self.stripe14[1] if self.stripe14 else ref14['width']
                        minimum=.48*width/max(1.,self.junc.lw or 0.)
                        self.follow.c=dict(original,min_w_k=max(original.get('min_w_k',.3),minimum))
                        if self.extra_stop:
                            self.follow.c.update(base_speed=min(.22,original['base_speed']),
                                                 max_cmd=min(.40,original['max_cmd']))
                        try:
                            pair14=super()._drive(an,dt)
                        finally:
                            self.follow.c=original
                        if self.extra_stop and not self.finished:
                            # 추가 전진 중에는 보라가 사라진 뒤에도 실제 조향점과 주변
                            # 본선이 일치해야 한다. 검출 실패 시 이전 출력은 사용하지 않는다.
                            x=self.follow.last_x
                            if (x is None or old is None or abs(x-old)>18 or self.follow.missed
                                    or self.follow.uncertain or sum(any(l<=x<=r and 22<=r-l+1<=72
                                        for l,r in row) for row in an.raw[4:12])<5):
                                self.stop('E14_N04_stripe_unconfirmed')
                                return 0.,0.
                        return pair14
                if (visit and plan.get('inner_edge') and self.choice and self.junc.in_split
                        and (self.ex.where() or {}).get('next_node')==path[1]
                        and (self.choice!='right' or (self.junc.last_onset or {}).get('route_side')!='right')):
                    self.stop('inner_fork_unconfirmed')
                    return 0.,0.
                if visit and self.check_launch and after_patch:
                    live = (survey02.blue_evidence(an) if options.resume_blue
                            else survey02.yellow_entry(an,ref_yellow) if options.resume_yellow
                            else survey02.pink_entry(an,ref_pink) if options.resume_pink
                            else (survey02.e11_lane(an) or (None,))[0] if options.resume_e11
                            else survey02.split_start(an,ref_main) if options.resume_fork
                            else survey02.e6_start(an,ref_lower) if options.resume_e6
                            else survey02.departure_x(an,previous_x,start=='N01',plan.get('inner_edge')=='E14'))
                    if live is None or abs(live-stable[-1]) > 12:
                        self.stop('survey_departure_changed')
                        return 0.,0.
                if (visit and path in (['N08','N06'],['N03','N02']) and old is not None
                        and an.patch_fracs[goal_color]>=.15
                        and not (self.choice or self.junc.in_split or self.crossing or self.v_plan)):
                    band=survey02.yellow_guide(an.raw_all,old)
                    if band:
                        from copy import copy
                        an=copy(an)
                        an.ctrl_idx,_,self.junc.lw=band
                        an.stem=None
                if (visit and after_patch and (path in (['N03','N02'],['N02','N07'],['N07','N01'])
                        or (start=='N01' and not options.resume_fork and self.odo<200))
                        and not self.patch.active
                        and not (self.choice or self.junc.in_split or self.crossing or self.v_plan or req)):
                    line=survey02.shadow_lane(an,previous_x if self.check_launch and not options.resume_e11 else old,start=='N01')
                    if line is not None:
                        an=line
                        self.junc.lw=an.widths[an.ctrl_idx][0]
                if (visit and path in (['N05','N08'],['N08','N06'],['N02','N07'],['N07','N01']) and self.patch.active is None
                        and not (req or self.choice or self.crossing or self.v_plan or self.junc.in_split)
                        and (self.ex.where() or {}).get('edge')==pp.edges[path[0],path[1]][0]):
                    measured=survey02.e6_view(an)
                    if measured is not None:
                        xx=measured.rows[measured.ctrl_idx][1][0]
                        if old is not None and abs(xx-old)<=22 and xx>=182:
                            an=measured
                            # 반사 조각(9px)과 복원된 선(약 50px)을 섞으면
                            # 원본 _line_x가 교차선으로 해석한다. 같은 행의 폭을 쓴다.
                            self.junc.lw=an.widths[an.ctrl_idx][0]
                            if self.check_launch:
                                print(pp.edges[path[0],path[1]][0],'stripe',xx,'width',self.junc.lw,flush=True)
                if (visit and plan.get('inner_edge')=='E14' and not (self.patch.active or req
                        or self.v_plan or self.crossing or self.ex.relocalized)):
                    if self.choice=='right' and self.junc.in_split and (self.ex.where() or {}).get('edge')=='E7':
                        # 162131은 안쪽 명령이 0.02~0.06으로 내려가 한쪽만 돌았다.
                        # 원본 Follower의 최소 궤도 출력을 분기 중에만 사용한다.
                        lefts=[(l+r)*.5 for l,r in an.raw_all[an.ctrl_idx] if r-l>=15 and r<160]
                        now=time.monotonic()
                        lx=lefts[0] if len(lefts)==1 else None
                        last=self.fork_progress
                        if last is None or (lx is not None and (last[1] is None or abs(lx-last[1])>=6)):
                            self.fork_progress=now,lx
                        elif self.turn14 not in ('align','brake') and now-last[0]>=tune['no_progress_s']:
                            self.stop('E14_progress_unconfirmed')
                            return 0.,0.
                        original=self.follow.c
                        self.follow.c=dict(original,min_track=tune['min_track'],
                                           max_cmd=min(original['max_cmd'],tune['outer_limit']))
                        if self.turn14=='done':
                            self.follow.c.update(base_speed=tune['curve_base'],min_track=tune['curve_min'],
                                                 max_cmd=min(original['max_cmd'],tune['curve_max']))
                        try:
                            return super()._drive(an,dt)
                        finally:
                            self.follow.c=original
                    elif (not self.choice and not self.junc.in_split and old is not None and old>=188
                            and (self.ex.where() or {}).get('edge')=='E14'):
                        stripe=survey02.e6_view(an)
                        if stripe is not None and abs(stripe.rows[stripe.ctrl_idx][1][0]-old)<=22:
                            an=stripe
                            self.junc.lw=an.widths[an.ctrl_idx][0]
                if visit and not (self.choice or self.crossing or self.v_plan or self.junc.in_split):
                    if self.patch.active=='red' and not 24<=(self.junc.lw or 0)<=68:
                        # N03 첫 화면의 T자 가로선 폭 143px을 본선 폭으로 쓰면
                        # 32~41px인 위쪽 세로선이 모두 사라진다. 실제 중앙 띠를 측정한다.
                        for group in (an.raw_all[-3:],an.raw_all[1:6]):
                            if all(len(row)==1 and 24<=row[0][1]-row[0][0]+1<=65
                                   and abs(sum(row[0])*.5-160)<22 for row in group):
                                pts=[sum(r[0])*.5 for r in group]
                                if max(pts)-min(pts)<=12:
                                    self.junc.lw=float(min(row[0][1]-row[0][0]+1 for row in group))
                                    break
                    stem = getattr(an, 'n04_stem', None)
                    if stem is not None and (old is None or abs(sum(stem[1])/2.-old) < .12*an.w):
                        from copy import copy
                        an = copy(an)
                        an.stem = stem
                    if not orange_leg and self.patch.active == 'orange':
                        an = orange_start_view(an, old, self.cfg['patch']['on_frac'] if self.check_launch else None)
                    if self.patch.active == 'green':
                        # N05 T자 통과 중 조향 줄 왼쪽 반사 조각(9px)이 본선 폭으로
                        # 고정된 사례. 중앙에서 연속된 네 줄의 실제 폭으로만 초기화한다.
                        if (origin_color == 'green' and (self.junc.lw or 0) < .055*an.w
                                and an.patch_fracs.get('green',0) >= self.cfg['patch']['on_frac']):
                            chain_widths = []
                            for row in an.raw_all[:an.ctrl_idx+1]:
                                bands = [(float(l+r)/2, r-l+1) for l,r in row
                                         if abs((l+r)/2-an.w*.5) <= .10*an.w
                                         and .075*an.w <= r-l+1 <= .17*an.w]
                                if len(bands)!=1:
                                    chain_widths = []
                                    continue
                                x,w = bands[0]
                                if chain_widths and (abs(x-chain_widths[-1][0]) > 6
                                                    or abs(w-chain_widths[-1][1]) > 6):
                                    chain_widths = []
                                chain_widths.append((x,w))
                                if len(chain_widths)==4 and (old is None or abs(x-old)<=.06*an.w):
                                    self.junc.lw = float(min(v for _,v in chain_widths))
                                    print('N05 stripe width',self.junc.lw,flush=True)
                                    break
                        an = orange_start_view(an,old,self.cfg['patch']['on_frac'] if self.check_launch else None,True)
                if options.resume_j02 and self.check_launch and (resume_pair(an, records) is None
                        or not self.junc.in_split or self.choice != 'left'):
                    self.stop('J02_resume_changed')
                    return 0., 0.
                # N01→N04 전용. 패치 확인 시 정차하고 카메라 하단까지 색이 빠지는지 본다.
                # 기존 거리 목표는 상한으로만 사용한다. 색 소실이 곧 차체 중앙을 뜻하지 않는다.
                if options.n04_visual and (self.n04_resume is not None or
                        (req.get('node') == 'N04' and req.get('reason') == 'nav_arrived')):
                    now = time.monotonic()
                    if (req.get('node') != 'N04' or req.get('reason') != 'nav_arrived'
                            or self.state != 'follow' or req.get('hold') or self.ex.relocalized
                            or self.choice or self.crossing or self.v_plan or self.junc.in_split
                            or an.hsv is None or not 0 < dt < .2):
                        self.stop('N04_visual_unconfirmed')
                        return 0., 0.
                    h,s,v = (an.hsv[:,:,i] for i in range(3))
                    if v.mean() <= 45:
                        self.stop('N04_image_dark')
                        return 0., 0.
                    lo,hi = PURPLE['hue']
                    mask = ((h >= lo) & (h <= hi) & (s >= PURPLE['patch_s_min'])
                            & (v >= PURPLE['patch_v_min']))
                    frac = float(mask.mean())
                    if self.n04_resume is None:
                        if self.patch.active != 'purple' or frac < .05:
                            self.stop('N04_visual_start_unconfirmed')
                            return 0., 0.
                        self.n04_resume = now + plan['first_stop_s']
                        self.n04_end = min(req['pos']+270, self.odo+plan['visual_limit_mm'])
                        req['pos'] = self.n04_end
                        self.n04_clear = 0
                        self.n04_low = False
                        self.n04_peak = frac
                        self.log.log('note', self._odo(), msg='N04_visual_first_stop', purple=frac)
                    if now < self.n04_resume:
                        self.n04_paused = True
                        self.last_cmd = (0., 0.)
                        self.steering_trace = None
                        return 0., 0.
                    if now-self.n04_resume >= plan['visual_timeout_s'] or req['pos'] != self.n04_end:
                        self.stop('N04_visual_limit')
                        return 0., 0.
                    self.n04_peak = max(self.n04_peak, frac)
                    if mask[3*len(mask)//4:].mean() >= .08:
                        self.n04_low = True
                    if frac < plan['exit_frac'] and an.patch_fracs.get('purple', 0.) < .01:
                        self.n04_clear += 1
                    else:
                        self.n04_clear = 0
                    if self.n04_clear >= plan['exit_frames']:
                        ok = self.n04_low and self.n04_peak >= .12 and v.mean() > 45
                        self.log.log('note', self._odo(), msg='N04_visual_end', peak=self.n04_peak,
                                     bottom=self.n04_low, purple=frac)
                        self.stop('N04_purple_clear' if ok else 'N04_visual_unconfirmed')
                        return 0., 0.
                if (orange_leg and self.choice and self.junc.in_split
                        and self.ex.where() and self.ex.where()['edge'] == 'E1'):
                    # E2는 카메라에서 왼쪽에 보이는 직진선. 오른쪽 E13 단독 추적 금지.
                    if (self.choice != 'left' or self.crossing or
                            (self.junc.last_onset or {}).get('route_side') != 'left'):
                        self.stop('J02_route_unconfirmed')
                        return 0., 0.
                    pair = super()._drive(an, dt)
                    if not self.finished and (self.follow.uncertain or self.follow.last_x is None
                            or old is None or self.follow.last_x-old > .12*an.w or min(pair) < 0):
                        self.stop('J02_left_track_lost')
                        return 0., 0.
                    return pair
                if (orange_leg and self.patch.active == 'orange' and not req
                        and not (self.choice or self.crossing or self.junc.in_split or self.v_plan)
                        and self.state == 'follow'):
                    an = orange_start_view(an, old, self.cfg['patch']['on_frac'] if self.check_launch else None)
                prior_near = self.near_streak
                self.near_streak = 0
                self.near_verified = False
                # N04 중심에서 J03까지 약 56mm. 먼 줄은 이미 두 갈래일 수 있다.
                # 보라색이 연속으로 줄어든 직후, 차체 쪽 두 줄에 본선이 남은 동안만
                # 기존 정차점까지 추적한다. 지선 선택과 시간 기반 직진은 하지 않는다.
                if (purple_leg and req.get('node') == 'N04' and req.get('reason') == 'nav_arrived'
                        and self.odo >= PURPLE['verified_approach_from_mm']):
                    frac = an.patch_fracs.get('purple', 0.)
                    if self.patch.active == 'purple':
                        self.purple_tail.append(frac)
                    remaining = req['pos'] - self.odo
                    if 0 < remaining <= 90 and frac < .10:
                        # 141112 회차: 종료 로그의 잔여 47.6은 현재 명령 적분 후 값.
                        # 이 시점은 적분 전이다. 직전 3장 이상 근거리 본선이 확인된
                        # 경우에만 한 프레임의 차이(최대 10 odo)를 전환 판정에 반영한다.
                        tail_limit = 60 if prior_near >= 3 else 50
                        if self.patch.active is None and self.tail_since is None:
                            h = list(self.purple_tail)
                            if (remaining <= tail_limit and len(h) >= 5 and max(h[:-3]) >= .06
                                    and max(h[-3:]) < .06 and frac <= .02):
                                self.tail_since = time.monotonic()
                        now = time.monotonic()
                        visible = self.patch.active == 'purple'
                        fading = (self.patch.active is None and self.tail_since is not None
                                  and now-self.tail_since <= .65 and remaining <= tail_limit)
                        rows = an.raw_all[-2:]
                        if ((visible or fading) and old is not None and 0 < dt < .2
                                and not (self.choice or self.crossing or self.v_plan or self.junc.in_split
                                         or self.ex.relocalized or self.follow.missed or self.follow.uncertain)
                                and not any(v >= .06 for c,v in an.patch_fracs.items() if c != 'purple')
                                and len(rows) == 2 and all(len(row)==1 for row in rows)):
                            (a,b),(c,d) = rows[0][0],rows[1][0]
                            x = (c+d)/2.
                            if (all(.08*an.w <= w <= .30*an.w for w in (b-a+1,d-c+1))
                                    and max(abs(a-c),abs(b-d)) <= .04*an.w
                                    and abs(x-old) <= .06*an.w and abs(x-an.w/2) <= .10*an.w):
                                from copy import copy as near_copy
                                an = near_copy(an)
                                an.ctrl_idx = len(an.rows)-1
                                an.stem = None
                                self.near_verified = True
                                self.near_streak = prior_near + 1
                                return super()._drive(an, dt)
                # 연속 감지 대기 중에도 현재 프레임에서 확인된 보라색 사이의 본선을 사용한다.
                measured = getattr(an, 'n04_stem', None)
                confirmed = (self.patch.active == 'purple' and req.get('node') == 'N04'
                             and req.get('reason') == 'nav_arrived')
                if ((purple_leg or orange_leg) and (confirmed or measured is not None)
                        and not (self.crossing or self.choice or self.v_plan or self.ex.relocalized)
                        and self.state == 'follow' and old is not None and an.hsv is not None
                        and abs(old-.5*an.w) < .16*an.w and an.stem is None
                        and not any(abs(x-old) <= .20*an.w for x in an.rows[an.ctrl_idx][1])):
                    # Border fragments can populate every row while hiding the
                    # main stripe from the global threshold. Recheck live pixels.
                    from agv.linecam import _local_stem
                    import numpy as numpy_local
                    ys = numpy_local.asarray([y for y,_ in an.rows])
                    stem = measured or _local_stem(an.hsv, ys, self.cfg['line'], an.ctrl_idx)
                    if stem is not None:
                        i, (a,b) = stem
                        x = (a+b)*.5
                        if (abs(i-an.ctrl_idx) <= 3 and abs(x-old) <= .1*an.w
                                and .07*an.w <= b-a+1 <= .21*an.w):
                            from copy import copy as copy_view
                            an = copy_view(an)
                            an.rows = list(an.rows)
                            an.widths = list(an.widths)
                            an.rows[an.ctrl_idx] = (int(ys[an.ctrl_idx]), [])
                            an.widths[an.ctrl_idx] = []
                            an.stem = stem
                return super()._drive(an, dt)

            def _enter_spur(self, req):
                if pick or green_center:
                    require(req.get('node') == ('D06' if self.second_leg else dest) and req.get('via') == 'tee'
                            and req.get('side') == ('left' if self.second_leg else side) and not self.ex.relocalized,
                            'pickup T mismatch')
                super()._enter_spur(req)
                if pick or green_center:
                    # Even on a charging patch, pick stops at the turn.
                    self.decision['at_turn'] = req['node']
                    print('PICK_TEE', req['node'], req['side'], flush=True)

            def _start_extra(self,reason):
                # 2호기 순회 전용. 원래 정지할 프레임부터 새 조향을 딱 한 번 이어 간다.
                # 이전 주행의 소요 시간이나 추정 거리를 그대로 재생하지 않는다.
                node=start if options.near_stop else goal
                where=self.ex.where() or {}
                if not extra_s:
                    self.stop(reason)
                    return
                if (self.extra_stop or not where.get('known') or where.get('last_node')!=node
                        or self.ex.relocalized or self.pending or self.check_launch):
                    self.stop('survey_extra_position_unconfirmed')
                    return
                self.extra_stop=(reason,node,self.odo)
                if not options.near_stop:
                    self._stop_req['pos']=self.odo+180.
                patch_motors[0].begin(extra_s)
                self.log.log('note',self._odo(),msg='survey_extra_start',node=node,seconds=extra_s)

            def _end_extra(self,dt):
                timer=patch_motors[0]
                if time.monotonic()<timer.until and 0<dt<.2:
                    return False
                timer.stop()
                reason,node,initial=self.extra_stop
                if not 0<dt<.2 or self.odo-initial>=180:
                    self.stop('survey_extra_limit')
                else:
                    self.log.log('note',self._odo(),msg='survey_extra_end',node=node,
                                 elapsed_s=round(timer.stopped_at-timer.began,3),
                                 extra_odo_mm=round(self.odo-initial,1))
                    self.stop(reason)
                return True

            def step(self, frame, dt):
                self.n04_paused = False
                if self.extra_stop and self._end_extra(dt):
                    return 0.,0.
                if self.align_e11 and not self.finished:
                    self.last_an=analyze(frame,self.cfg)
                    line=survey02.e11_lane(self.last_an)
                    x=line[0] if line else None
                    motors=e11_motors[0]
                    self.stall.update(frame,self._sent)
                    self.t+=dt
                    self.steering_trace=dict(mode='E11_align',target=x,previous=stable[-1],
                                             reason='stripe' if line else 'lost',uncertain=not line)
                    if motors.expired or (not self.e11_braking and motors.deadline and time.monotonic()>=motors.deadline):
                        motors.stop()
                        self.stop('E11_timeout')
                        return 0.,0.
                    if (not line or not 0<dt<.2 or self.stall.stalled
                            or not -38<=x-stable[-1]<=12 or self.ex.relocalized
                            or (self.ex.where() or {}).get('edge')!='E11'):
                        motors.stop()
                        self.stop('E11_line_unconfirmed')
                        return 0.,0.
                    stable.append(x)
                    aligned=125<=x<=212 and 118<=line[1]<=210
                    if not self.e11_braking:
                        if x>212:
                            w=min(.22,self.rc['pivot_speed'])
                            self._sent=(w,-w)
                            return self._sent
                        motors.stop()
                        self._sent=self.last_cmd=(0.,0.)
                        self.e11_braking=True
                        if not aligned or motors.expired:
                            self.stop('E11_not_aligned')
                        return 0.,0.
                    if not aligned or not motors.done or motors.expired:
                        self.stop('E11_not_aligned')
                        return 0.,0.
                    self.align_e11=False
                    self.follow.reacquire()
                    self.follow.last_x=x
                    self.log.log('note',self._odo(),msg='E11_aligned',x=x,source=stopped)
                    return 0.,0.
                if visit and not options.near_stop and not self.extra_stop and not self.finished:
                    req = self._stop_req or {}
                    if (self.visit_tail is None and req.get('reason')=='nav_arrived'
                            and req.get('node')==goal and not req.get('hold') and self.odo>=req['pos']
                            and self.patch.active==goal_color and not self.follow.missed
                            and not self.follow.uncertain and self.state=='follow'
                            and not (self.choice or self.crossing or self.v_plan or self.junc.in_split
                                     or self.ex.relocalized or self.stall.stalled)):
                        # 합류점 직후 N02도 색 이벤트가 보류될 수 있다(160225).
                        # 이번 주행에 실제 들어온 목표색을 도착 판단 전에 반영한다.
                        if (goal in ('N02','N03','N04') and self.pending is not None
                                and any(ev['type']=='patch' and ev['fields'].get('color')==goal_color
                                        for ev in self.held)):
                            self._flush_pending()
                        loc = self.ex.where() or {}
                        if (loc.get('known') and loc.get('last_node')==goal and not self.ex.relocalized
                                and self._stop_req is req and not self.finished):
                            self.visit_tail = (time.monotonic(),self.odo)
                            req['pos'] = self.odo+450.
                            self.log.log('note',self._odo(),msg='survey_approach',node=goal,limit_s=3.5)
                    if self.visit_tail is not None and (self.odo-self.visit_tail[1]>=450
                            or time.monotonic()-self.visit_tail[0]>=3.5 or not 0<dt<.2
                            or req.get('reason')!='nav_arrived' or req.get('node')!=goal or req.get('hold')):
                        self.stop('survey_approach_limit')
                        return 0.,0.
                # 2호기 N01→N04 시험 전용. 패치 길이와 차체 잔여 거리는 별개다.
                # 최초 정상 도착점에서 한 번만 정차하고, 이후 거리도 기존 명령 적분값으로 잰다.
                if orange_leg and options.n04_mm and not self.finished:
                    req = self._stop_req or {}
                    planned = req.get('reason') == 'nav_arrived' and req.get('node') == 'N04'
                    now = time.monotonic()
                    if self.n04_resume is None and planned and self.odo >= req['pos']:
                        if (self.patch.active != 'purple' or self.ex.relocalized or self.state != 'follow'
                                or self.choice or self.crossing or self.junc.in_split or self.v_plan
                                or self.follow.missed or self.follow.uncertain or req.get('hold')):
                            self.stop('N04_first_stop_unconfirmed')
                            return 0., 0.
                        self.n04_resume = now + plan['first_stop_s']
                        self.n04_end = self.odo + plan['extra_follow_mm']
                        req['pos'] = self.n04_end
                        self.log.log('note', self._odo(), msg='N04_first_stop', at=self.n04_end)
                        self.last_cmd = self._sent = (0., 0.)
                        return 0., 0.
                    if self.n04_resume is not None:
                        if now < self.n04_resume:
                            return 0., 0.
                        if (not planned or req.get('pos') != self.n04_end or now-self.n04_resume >= 2.0
                                or not 0 < dt < .2):
                            self.stop('N04_extra_limit')
                            return 0., 0.
                if not self.near_verified or not 0 < dt < .2:
                    self.near_streak = 0
                self.near_verified = False
                if chain and self.state != 'hold':
                    if self.leg_start is None:
                        self.leg_start = time.monotonic()
                    if time.monotonic() - self.leg_start >= plan['leg_timeout_s']:
                        self.stop('pickup_leg_timeout')
                        return 0., 0.
                departure = getattr(self.ex, 'departure', None)
                if departure is None:
                    self.cfg['follow'].update(lost_timeout_s=0, search_timeout_s=0)
                # D08 하늘색 테이프에서 일부 픽셀이 파랑으로 분류된다.
                # 출발 확인 중에만 단일 색 판정 기준을 높인다. 본선은 원래 값 유지.
                ready = departure is not None and departure.phase == 'ready'
                normal = self.cfg['patch']
                if ready:
                    self.cfg['patch'] = dict(normal, on_frac=max(.30, normal['on_frac']))
                self.light_info=None
                try:
                    pair = super().step(frame, dt)
                finally:
                    self.cfg['patch'] = normal
                if self.light_info and self.steering_trace:
                    self.steering_trace['light']=self.light_info
                if ready and self.finished and self.last_an is not None:
                    an = self.last_an
                    print('D08 CHECK colors', {c: round(f, 3) for c, f in an.patch_fracs.items() if f},
                          'ctrl', an.rows[an.ctrl_idx], 'width', an.widths[an.ctrl_idx],
                          'near', an.raw[an.ctrl_idx:], flush=True)
                if arrive:
                    if visit and self.visit_tail is not None and not self.extra_stop and not self.finished:
                        a = self.last_an
                        f = a.patch_fracs
                        fraction = f.get(goal_color,0.)
                        if goal_color=='skyblue':
                            fraction += f.get('blue',0.)
                        elif goal_color=='blue':
                            fraction += f.get('skyblue',0.)
                        if (self.choice or self.crossing or self.junc.in_split or self.v_plan
                                or self.ex.relocalized or self.state!='follow' or not self._stop_req
                                or self.follow.uncertain or self.follow.missed or self.stall.stalled
                                or self.patch.active not in (None,goal_color) or a.hsv is None
                                or a.hsv[:,:,2].mean()<45 or self.follow.last_x is None
                                or abs(self.follow.last_x-160)>60 or min(pair)<0 or max(pair)>.45):
                            self.stop('survey_approach_unconfirmed')
                            return 0.,0.
                        if e14_once:
                            # 164905 기록의 보라 정차 장면을 연속 확인한 뒤 한 번만 시작.
                            # 색 소실 뒤 추가 1초는 이 시험에서 사용하지 않는다.
                            elapsed=time.monotonic()-self.visit_tail[0]
                            match=(self.patch.active=='purple' and self.stripe14 and
                                   abs(self.follow.last_x-self.stripe14[0])<=6 and
                                   fraction>=ref14['purple']-.10 and not self.pending and
                                   not self.lost_s and not self.search_side and 0<dt<.2)
                            self.count14=self.count14+1 if match else 0
                            if elapsed>ref14['approach_s']+.35 or self.patch.active!='purple':
                                self.stop('E14_N04_reference_unconfirmed')
                                return 0.,0.
                            if self.count14>=3 and elapsed>=ref14['approach_s']-.10:
                                self.log.log('note',self._odo(),msg='E14_N04_reference',source=ref14['run'],
                                             x=self.stripe14[0],width=self.stripe14[1],purple=fraction)
                                self._start_extra('nav_arrived')
                                if self.finished:
                                    return 0.,0.
                        else:
                            self.clear_count = self.clear_count+1 if fraction<.015 else 0
                        if not e14_once and self.clear_count>=3 and self.patch.active is None:
                            self.log.log('note',self._odo(),msg='survey_color_clear',node=goal)
                            self._start_extra('nav_arrived')
                            if self.finished:
                                return 0.,0.
                    if options.near_stop and not self.extra_stop and not self.finished:
                        now = time.monotonic()
                        if self.near_time is None:
                            self.near_time = now
                        a = self.last_an
                        h,s,v = (a.hsv[:,:,i] for i in range(3))
                        green = (h>=40)&(h<=90)&(s>=55)&(v>=55)
                        if origin_color=='red':
                            green=((h<=9)|(h>=170))&(s>=65)&(v>=50)
                        bottom = float(green[3*a.h//4:].mean())
                        self.green_low |= bottom > .12
                        self.green_clear = self.green_clear+1 if green.mean() < .015 and bottom < .03 else 0
                        if (self.odo>=450 or now-self.near_time>=3.5 or v.mean()<45 or self.choice
                                or self.crossing or self.junc.in_split or self._stop_req or self.ex.relocalized
                                or self.state != 'follow' or self.follow.uncertain or self.follow.missed
                                or self.follow.last_x is None or abs(self.follow.last_x-160)>60
                                or self.patch.active not in (None,origin_color) or min(pair)<0 or max(pair)>.45
                                or self.stall.stalled or not 0<dt<.2):
                            print(start,'CHECK',round(now-self.near_time,3),'s',round(self.odo,1),'odo',
                                  origin_color,round(bottom,3),'x',self.follow.last_x,'width',self.junc.lw,
                                  'uncertain',self.follow.uncertain,'dt',round(dt,3),'LR',pair,flush=True)
                            self.stop(start+'_near_limit')
                            return 0., 0.
                        if self.green_clear>=3:
                            if not self.green_low:
                                self.stop(start+'_near_unconfirmed')
                                return 0.,0.
                            self._start_extra(start+'_'+origin_color+'_clear')
                            if self.finished:
                                return 0.,0.
                    if visit and not self.finished:
                        if (self.patch.active not in (None,origin_color,goal_color)
                                or self.ex.relocalized or self.state != 'follow' or self.v_plan
                                or self.lost_s or self.search_side or self.follow.missed or self.stall.stalled
                                or self.follow.last_x is None or dt >= .2
                                or self.odo + plan.get('spent_odo',0) > 3.5*plan['map_path_mm']+200):
                            self.stop('survey_track_or_route_unconfirmed')
                            return 0., 0.
                        if self.extra_stop:
                            _,node,initial=self.extra_stop
                            loc=self.ex.where() or {}
                            if (self.choice or self.crossing or self.junc.in_split or self.follow.uncertain
                                    or self.pending or self._dock or self._park or not 0<dt<.2
                                    or not loc.get('known') or loc.get('last_node')!=node
                                    or self.odo-initial>=180. or abs(self.follow.last_x-160)>60
                                    or min(pair)<=0 or max(pair)>.45 or self.last_an.hsv is None
                                    or self.last_an.hsv[:,:,2].mean()<45
                                    or self.patch.active not in (None,origin_color if options.near_stop else goal_color)
                                    or (not options.near_stop and (self._stop_req or {}).get('node')!=goal)):
                                patch_motors[0].stop()
                                self.stop('survey_extra_unconfirmed')
                                return 0.,0.
                            if self._end_extra(dt):
                                return 0.,0.
                    if self.n04_paused:
                        return 0., 0.
                    if self.n04_resume is not None and not self.finished:
                        x = self.follow.last_x
                        if (self.state != 'follow' or self.choice or self.crossing or self.v_plan
                                or self.junc.in_split or self.ex.relocalized or self.follow.missed
                                or self.follow.uncertain or x is None or abs(x-160) > 40
                                or min(pair) <= 0 or max(pair) > .40 or self.stall.stalled
                                or self.patch.active not in (None, 'purple')):
                            self.stop('N04_extra_line_unconfirmed')
                            return 0., 0.
                    if purple_leg and not self.finished and self.odo >= PURPLE['verified_approach_from_mm']:
                        req = self._stop_req or {}
                        if self.odo >= plan.get('max_odo_mm', PURPLE['verified_approach_from_mm']):
                            self.stop('N04_distance_limit')
                            return 0., 0.
                        if ((self.patch.active != 'purple' and not self.near_verified) or req.get('node') != 'N04'
                                or req.get('reason') != 'nav_arrived' or self.state != 'follow'
                                or self.choice or self.crossing or self.v_plan or self.follow.missed
                                or self.follow.uncertain or self.follow.last_x is None
                                or abs(self.follow.last_x-160) > 40 or min(pair) <= 0):
                            self.stop('N04_approach_unconfirmed')
                            print('N04_stop_check', dict(
                                         patch=self.patch.active, near=self.near_verified,
                                         remaining=round(req['pos']-self.odo,1) if req.get('pos') is not None else None,
                                         tail_started=self.tail_since is not None,
                                         state=self.state, choice=self.choice, split=bool(self.junc.in_split),
                                         x=self.follow.last_x, missed=self.follow.missed,
                                         uncertain=bool(self.follow.uncertain), forward=min(pair)>0), flush=True)
                            return 0., 0.
                    if self.check_launch:
                        self.check_launch = False
                        x = self.follow.last_x
                        if (self.finished or x is None or abs(x-160) > (92 if options.resume_e6 else 64 if visit and after_patch else 40)
                                or (visit and after_patch and abs(x-stable[-1])>12) or min(pair) <= 0
                                or ((not visit or origin_color!='purple') and
                                    self.last_an.patch_fracs.get('purple', 0) >= normal['on_frac'])):
                            if not self.finished:
                                self.stop(route[0] + '_start_unconfirmed')
                            return 0., 0.
                    if self.ex.relocalized and not self.finished:
                        self.stop('unexpected_route')
                    if not self.finished and (self._dock is not None or self._park is not None):
                        self.stop('unexpected_dock')
                    if not self.finished and self.state == 'pivot' and self._piv.get('kind') == 'spur_in':
                        # The stock runner brakes on this frame, before any turn output.
                        valid = (green_center and self._piv.get('axle') is not None
                                 and self._piv['side'] == side and pair == (0., 0.)
                                 and (self.decision or {}).get('at_turn') == dest)
                        self.stop('N05_center_stop' if valid else 'unexpected_spur_turn')
                        return 0., 0.
                    return (0., 0.) if self.finished else pair
                if pick:
                    if self.finished:
                        return 0., 0.
                    pivot = self._piv if self.state == 'pivot' else {}
                    node = 'D06' if self.second_leg else dest
                    turn = 'left' if self.second_leg else side
                    if (self.ex.relocalized or self._dock is not None
                            or (pivot.get('kind') == 'spur_in' and
                                (not pivot.get('axle') or pivot['side'] != turn
                                 or (self.decision or {}).get('at_turn') != node))
                            or (self._park and not self._park.get('at_turn'))):
                        self.stop('pickup_route_unconfirmed')
                        return 0., 0.
                    if pivot.get('kind') == 'spur_in' and self.verified_turn != node:
                        self.verified_turn = node
                        print('PICK_PIVOT', node, turn, flush=True)
                    return pair
                if self.finished:
                    return 0., 0.
                if self.ex.relocalized or self.patch.active not in (None, 'skyblue', 'green'):
                    self.stop('unexpected_route')
                    return 0., 0.
                if self.patch.active == 'green' or self.ex.at_node == 'N05' or self.green_at:
                    if not plan['stop_mm']:
                        self.stop('green_detected')
                        return 0., 0.
                    if (self.ex.departure is not None or self.ex.at_node != 'N05'
                            or (self._stop_req or {}).get('node') != 'N05'
                            or self.state != 'follow' or self.choice or self.search_side
                            or self.lost_s or self.follow.missed or self.patch.active == 'skyblue'):
                        self.stop('green_approach_unconfirmed')
                        return 0., 0.
                    if self.green_at is None:
                        self.green_at = (self.odo, time.monotonic())
                    if (self.odo-self.green_at[0] >= plan['stop_mm']
                            or time.monotonic()-self.green_at[1] >= 2.0):
                        self.stop('green_approach_limit')
                        return 0., 0.
                return pair

        # Before make_motors, wait for stable D08 observations. The original
        # Inward tracker must still confirm the full T on fresh frames.
        from agv.linecam import analyze
        open_camera = explore.open_camera if circuit is None else circuit.camera
        vision = explore.load_config(str(CONFIG), 'physical-2')
        if visit and 'N07' in path:
            survey02.pink_config(vision)

        def d08_camera(spec, camera_cfg):
            cam = open_camera(spec, dict(camera_cfg, lock_exposure=False))
            try:
                start = time.monotonic()
                good = 0
                while True:
                    frame = cam.read()
                    require(frame is not None, 'D08 camera unavailable')
                    an = analyze(frame, vision)
                    colors = [k for k, v in an.patch_fracs.items() if v >= .30]
                    xs = an.rows[an.ctrl_idx][1]
                    good = good+1 if colors == ['skyblue'] and len(xs) == 1 else 0
                    elapsed = time.monotonic()-start
                    if elapsed >= 3:
                        import cv2
                        path = out / 'd08-camera.jpg'
                        if cv2.imwrite(str(path), frame):
                            print('IMAGE', path)
                        raise RuntimeError('D08 camera not ready: colors=%s row=%s' %
                                           (an.patch_fracs, xs))
                    if elapsed >= .5 and good >= 3:
                        print('D08 camera ready', xs, flush=True)
                        return cam
            except BaseException:
                cam.close()
                raise

        orange_confirmed = False
        survey_ready = False
        after_patch = False
        stable = deque(maxlen=3)
        resume_views = deque(maxlen=3)
        def mainline_camera(spec, camera_cfg):
            nonlocal orange_confirmed, survey_ready, after_patch, previous_x
            cam = open_camera(spec, dict(camera_cfg, lock_exposure=False))
            try:
                begin = time.monotonic()
                stable.clear()
                while True:
                    frame = cam.read()
                    require(frame is not None, route[0] + ' camera unavailable')
                    an = analyze(frame, vision)
                    if visit:
                        import survey02
                        an = survey02.light_view(an,previous_x)
                        if circuit is not None and circuit.index==0 and start=='N04':
                            # 순회 전에 N04 안에 수동으로 다시 놓았다. 이전 정차 x를 강제하지 않고
                            # 양옆이 분명한 현재의 단일 선을 중앙에서 연속 확인한다.
                            previous_x=None
                            bands=an.raw_all[8:13]
                            if len(bands)==5 and all(len(row)==1 and survey02.TAPE_MIN<=row[0][1]-row[0][0]+1<=survey02.TAPE_MAX
                                                     for row in bands):
                                xs=[sum(row[0])*.5 for row in bands]
                                if abs(xs[2]-160)<=32 and max(xs)-min(xs)<=16:
                                    previous_x=xs[2]
                        x = survey02.origin(an, origin_color, vision['patch'], purple_evidence, orange_start_view)
                        if origin_color == 'green' and an.patch_fracs.get('green',0) >= vision['patch']['on_frac']:
                            local = orange_start_view(an, None, vision['patch']['on_frac'], True)
                            if local is not an:
                                x = sum(local.stem[1])*.5 if local.stem else local.rows[an.ctrl_idx][1][0]
                        departure = x is None and previous_x is not None
                        if departure:
                            x = survey02.departure_x(an,previous_x,start=='N01',plan.get('inner_edge')=='E14')
                        if options.resume_e6:
                            x = survey02.e6_start(an,ref_lower)
                            departure = True
                        if options.resume_e11:
                            lane=survey02.e11_lane(an,ref_e11)
                            x=lane[0] if lane else None
                            departure=True
                        if options.resume_fork:
                            x = survey02.split_start(an,ref_main)
                            departure = True
                        if options.resume_blue:
                            x = survey02.blue_evidence(an)
                            departure = True
                        if options.resume_pink:
                            x=survey02.pink_entry(an,ref_pink)
                            departure=True
                        if options.resume_yellow:
                            x=survey02.yellow_entry(an,ref_yellow)
                            departure=True
                        if after_patch != departure:
                            stable.clear()
                            after_patch = departure
                        elapsed = time.monotonic()-begin
                        if elapsed >= 3:
                            import cv2
                            cv2.imwrite(str(out/'origin.png'),frame)
                            raise RuntimeError('origin unconfirmed %s x=%s colors=%s photo=%s' %
                                               (start,x,an.patch_fracs,out/'origin.png'))
                        if x is None or elapsed < .5:
                            stable.clear()
                            continue
                        stable.append(x)
                        if len(stable)==3 and max(stable)-min(stable) <= .05*an.w:
                            survey_ready = True
                            orange_confirmed = orange_leg
                            print('CAMERA', start, list(stable), flush=True)
                            return cam
                        continue
                    if options.resume_j02:
                        x = resume_pair(an, records)
                        elapsed = time.monotonic()-begin
                        if elapsed >= 3:
                            import cv2
                            if cv2.imwrite(str(out/'j02-camera.jpg'), frame):
                                print('IMAGE', out/'j02-camera.jpg', 'raw', an.raw_all[an.ctrl_idx-2:], flush=True)
                            raise RuntimeError('J02 live pair unconfirmed: %s' % (an.rows[an.ctrl_idx-2:],))
                        if x is None or elapsed < .5:
                            resume_views.clear()
                            continue
                        resume_views.append(an)
                        xs = [v.rows[v.ctrl_idx][1][0] for v in resume_views]
                        if len(xs) == 3 and max(xs)-min(xs) <= 8:
                            orange_confirmed = True
                            print('J02 camera ready', xs, flush=True)
                            return cam
                        continue
                    orange_ok = True
                    if orange_leg:
                        view = orange_start_view(an, launch_min=vision['patch']['on_frac'])
                        orange_ok = view is not an or an.patch_fracs.get('orange',0) >= vision['patch']['on_frac']
                        an = view
                    elapsed = time.monotonic()-begin
                    points = []
                    for _, xs in an.rows[an.ctrl_idx-2:an.ctrl_idx+3]:
                        near = [x for x in xs if abs(x-.5*an.w) <= .125*an.w]
                        if len(near) == 1:
                            points.append(near[0])
                    if orange_leg and hasattr(an, 'n01_upper_points'):
                        points = an.n01_upper_points
                    purple, _ = purple_evidence(an, vision['patch'])
                    if (orange_ok and elapsed >= .5 and len(points) >= 3 and max(points)-min(points) <= .1*an.w
                            and purple < vision['patch']['on_frac']):
                        stable.append(sum(points)/len(points))
                    else:
                        stable.clear()
                    if elapsed >= 3:
                        import cv2
                        photo = str(out / (route[0].lower()+'-camera.jpg'))
                        if cv2.imwrite(photo, frame):
                            print('IMAGE', photo, 'orange=%.3f' % an.patch_fracs.get('orange',0), flush=True)
                        raise RuntimeError('%s start unconfirmed: center=%s purple=%.3f' % (route[0],points,purple))
                    if len(stable) == 3 and max(stable)-min(stable) < .05*an.w:
                        orange_confirmed = orange_leg
                        print(route[0], 'camera ready', list(stable), flush=True)
                        return cam
            except BaseException:
                cam.close()
                raise

        if route[0] == 'D08':
            explore.open_camera = d08_camera
            explore.Navigator = SpurNavigator
        elif purple_leg or orange_leg or visit:
            explore.open_camera = mainline_camera
        else:
            explore.open_camera = lambda spec, config: open_camera(spec, dict(config, lock_exposure=False))
        explore.ExploreRunner = GreenRunner
        if visit:
            e11_motors=[]
            patch_motors=[]
            make_base_motors=explore.make_motors if circuit is None else circuit.motors
            def make_survey_motors(config):
                base=make_base_motors(config)
                if options.resume_e11 or plan.get('inner_edge')=='E14':
                    base=survey02.E11Motors(base,armed=options.resume_e11)
                    e11_motors.append(base)
                protected=survey02.PatchStop(base,e14_once=e14_once)
                patch_motors.append(protected)
                return protected
            explore.make_motors=make_survey_motors
    if reverse or mode == 'green' or pick or arrive:
        out = (HERE/'survey-runs' if visit else ROOT/'data'/'runs') / (time.strftime('%Y%m%d-%H%M%S-') + mode)
        if reverse:
            args.append('--reverse')
        args.extend(['--record', '--out', str(out)])
        if mode == 'green' or pick or arrive:
            out.mkdir(parents=True, exist_ok=False)
            if circuit is not None:
                circuit.out=out
                plan.update(circuit=circuit.session,leg=circuit.index+1,pause_s=3.)
            (out / (mode+'-plan.json')).write_text(json.dumps(plan, indent=2), encoding='utf-8')
        if (pick or green_center) and path == ['D08','N08','N05']:
            tee_approach.AxleApproach = GreenAxle
        try:
            return explore.main(args)
        finally:
            if (pick or green_center) and path == ['D08','N08','N05']:
                tee_approach.AxleApproach = original_axle
            # Read only after the original drive loop has stopped the motors.
            try:
                with (out / 'steering.jsonl').open(encoding='utf-8') as log:
                    for line in deque(log, maxlen=4):
                        row = json.loads(line)
                        d = row.get('decision') or {}
                        print('CURVE', row['frame'], 'x', d.get('target'), 'mode', d.get('mode'),
                              'reason', d.get('reason'), 'patch', row.get('patch'),
                              'lost_s', row.get('lost_s'), 'LR', row['left'], row['right'])
            except (OSError, ValueError, KeyError) as error:
                print('Steering log unavailable:', error)
            if arrive:
                try:
                    route_book(pp)
                    print('ROUTE LOG', out.name, flush=True)
                except (OSError,ValueError,KeyError,RuntimeError) as error:
                    print('Route log unavailable:', error)
    return explore.main(args)


def interrupt(*args):
    raise KeyboardInterrupt()


if __name__ == '__main__':
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, interrupt)
    try:
        with (HERE / 'drive.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sys.exit(main())
    except KeyboardInterrupt:
        sys.exit('STOP: interrupted')
    except Exception as exc:
        traceback.print_exc()
        sys.exit('STOP: ' + str(exc))
