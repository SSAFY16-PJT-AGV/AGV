# -*- coding: utf-8 -*-
"""2호기 오프라인 경로·위치 추정. 카메라, 서보, 모터, 통신에 접근하지 않는다.

python3 -B patch_plan.py
python3 -B patch_plan.py N05
python3 -B patch_plan.py N03 --start N05 --via N08 --distance-mm 120
python3 -B patch_plan.py N05 --events /path/to/events.jsonl

실측 후에만 --record tee 또는 --record stop 과 --used-mm, --short-mm,
--run 을 함께 지정한다. 짧게 갔으면 양수, 지나쳤으면 음수. 단위는 mm.
tee는 가로선 인식 후 회전까지의 설정 거리, stop은 색 감지 후 추가 전진 거리.
시작 실패나 선 소실은 오차 표본으로 등록하지 않는다. green 주행은 등록한
동일 기체·지도·카메라·진입 방향의 보정 중앙값을 다음 출발 전 표시하고 사용한다.
"""
import argparse
import json
import math
import statistics
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE / 'agv-e8954d6'
sys.path.insert(0, str(ROOT))
from agv.nav import NavMap

def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))

cfg = read(BASE / 'patches02.json')
source = ROOT / 'maps' / 'mat_ssafy_v3.json'
raw = read(source)
graph = NavMap.load(str(source))
nodes = {n['id']: n for n in raw['nodes']}
patches = cfg['patches']
ring = cfg['mainline']
samples = BASE / 'measured-02.jsonl'
edges = {}
for e in raw['edges']:
    a, b = e['from'], e['to']
    shape = e.get('shape') or [nodes[a]['pos'], nodes[b]['pos']]
    edges[a,b] = (e['id'], shape)
    if e.get('bidirectional') and not e.get('directed'):
        edges[b,a] = (e['id']+'~r', shape[::-1])

def require(ok, reason):
    if not ok:
        raise ValueError(reason)

def resolve(s):
    for n, p in patches.items():
        if s.lower() in (n.lower(), p[0], p[1], p[0]+'색'):
            return n
    if s in ('하늘','하늘색'):
        return 'N08'
    return s.upper()

def route_to(start, goal, via):
    require(goal in patches, '목표는 N01~N08 또는 색 이름')
    if start == cfg['first_start']:
        require(not via, 'D08은 N08을 향하는 고정 출발점')
        route = cfg['first_routes'][goal]
    else:
        require(start in patches, '현재 정차 패치를 지정하세요')
        if goal == start:
            return [start]
        i = ring.index(start)
        require(via in (ring[i-1], ring[(i+1)%len(ring)]),
                '실제 차체가 향한 다음 노드를 --via {} 또는 --via {} 로 지정하세요'.format(
                    ring[i-1], ring[(i+1)%len(ring)]))
        step = -1 if via == ring[i-1] else 1
        route = [start]
        while route[-1] != goal:
            i = (i+step) % len(ring)
            route.append(ring[i])
    graph.route_edges(route)
    return route

def segments(route):
    for a,b in zip(route, route[1:]):
        edge, line = edges[a,b]
        for u,v in zip(line, line[1:]):
            length = math.hypot(v[0]-u[0], v[1]-u[1])
            if length:
                yield edge,u,v,length

def estimate(route, mm):
    # 제자리 회전은 제외하고 진행 방향을 따라 지도 선 위의 거리를 보간한다.
    require(math.isfinite(mm) and mm >= 0, '거리값 오류')
    for edge,u,v,length in segments(route):
        if mm <= length:
            return edge, [round(x+(y-x)*mm/length,1) for x,y in zip(u,v)]
        mm -= length
    require(mm < .001, '입력 거리가 경로 길이를 초과합니다')
    return route[-1], nodes[route[-1]]['pos']

def keys(route):
    result = {}
    if len(route) > 1:
        result['stop'] = 'stop:' + '>'.join(route[-2:])
    if route[0] == 'D08' and len(route) >= 3:
        edge = graph.spur_exit('D08', route)
        side = graph.spur_side_at('N08', graph.dir(edge))
        require(side in ('left','right'), '출차 방향 확인 필요')
        result['tee'] = 'tee:' + '>'.join(route[:3]) + ':' + side
    return result

def green_plan(tilt, override=None):
    require(cfg['map_id']==raw['map_id']=='mat_ssafy_v3' and cfg['robot']=='physical-2'
            and cfg['tilt_ticks']==tilt and cfg['first_start']=='D08', '2호기 보정 프로필 불일치')
    r = route_to(cfg['first_start'], 'N05', None)
    require(r == ['D08','N08','N05'] and graph.by_color.get('green')=='N05'
            and graph.by_color.get('skyblue')=='N08', 'D08 → N05 경로 확인 필요')
    groups = keys(r)
    profile = [cfg['map_id'], cfg['robot'], tilt]
    vals = {'tee': [], 'stop': []}
    seen = set()
    if samples.is_file():
        with samples.open(encoding='utf-8') as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get('profile') != profile or row.get('key') not in groups.values():
                    continue
                kind = next(k for k,v in groups.items() if v==row['key'])
                ident = (kind, row['run'])
                require(row['run'].strip() and ident not in seen, '실측 회차 중복 또는 누락')
                seen.add(ident)
                used, error = row['used_mm'], row['short_mm']
                value = used + error
                limit = graph.spur_length('D08') if kind=='tee' else 150
                require(all(math.isfinite(x) for x in (used,error,value))
                        and 0 <= used <= limit and 0 <= value <= limit
                        and (kind!='tee' or (0 < used < limit and 0 < value < limit))
                        and math.isclose(row['suggested_mm'],value), '실측 보정 범위 확인 필요')
                vals[kind].append(value)
    ctrl = override if override is not None else (
        statistics.median(vals['tee']) if vals['tee'] else cfg['green_trial']['ctrl_mm'])
    stop = statistics.median(vals['stop']) if vals['stop'] else 0
    require(0 < ctrl < graph.spur_length('D08') and 0 <= stop <= 150, '보정 거리 오류')
    return dict(route=r, ctrl_mm=ctrl, stop_mm=stop, counts={k:len(v) for k,v in vals.items()},
                override=override is not None, goal_xy_mm=nodes['N05']['pos'])


def log_summary(path, route):
    # Do not merge odometry across turns, lost tracking, or different robots.
    with path.open(encoding='utf-8-sig') as f:
        first = json.loads(next(f, '{}'))
        require(first.get('type') == 'start', 'events.jsonl 시작 정보 없음')
        print('로그', first.get('robot'), first.get('mode'), first.get('geom'))
        if first.get('mode') != 'drive' or first.get('robot') not in ('physical-1','physical-2','agv1'):
            print('비주행 또는 출처 미확인 자료, 보정 제외')
            return
        for line in f:
            if not line.strip():
                continue
            e = json.loads(line)
            if e.get('msg') == 'nav_target' and e.get('route'):
                require(e['route'] == route, '기록 경로가 선택 경로와 다릅니다')
            if e.get('type') == 'patch':
                n = graph.by_color.get(e.get('color'))
                print('색 관측', n, '지도 기준점', nodes.get(n,{}).get('pos'), 'odo', e.get('odo_mm'))
            if e.get('msg') in ('spur_center','spur_out_pivot','spur_start','spur_guide'):
                print(e['msg'], 'odo', e.get('odo_mm'), '회전 예정', e.get('at'), '방향', e.get('dir'))
            if e.get('type') == 'end':
                print('종료', e.get('reason'), 'odo', e.get('odo_mm'))

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('goal', nargs='?', type=resolve)
    ap.add_argument('--start', default=cfg['first_start'], type=resolve)
    ap.add_argument('--via', type=resolve)
    ap.add_argument('--distance-mm', type=float)
    ap.add_argument('--events', type=Path)
    ap.add_argument('--record', choices=['tee','stop'])
    ap.add_argument('--run')
    ap.add_argument('--used-mm', type=float)
    ap.add_argument('--short-mm', type=float)
    a = ap.parse_args()
    require(raw['map_id']==cfg['map_id'], '지도 버전 확인 필요')
    for n,p in patches.items():
        require(nodes[n]['color']==p[1] and nodes[n]['pos']==p[2:], '좌표 또는 색 불일치 '+n)
    if not a.goal:
        require(len(sys.argv)==1, '목표 패치를 지정하세요')
        for n,p in sorted(patches.items()):
            route = route_to('D08',n,None)
            print(n,p[0],p[2:],round(sum(s[-1] for s in segments(route)),1),'mm', ' -> '.join(route))
        return
    r = route_to(a.start,a.goal,a.via)
    print(' -> '.join(r), '목표 중심 mm', nodes[r[-1]]['pos'])
    print('지도 선 길이 mm',round(sum(s[-1] for s in segments(r)),1))
    if len(r)==1:
        print('현재 패치와 목표 동일')
    if r==['D08','N08']:
        print('지선 직진 정차 별도 보정 필요. 본선 출차 명령 사용 금지')
    for idx,(u,v) in enumerate(zip(r,r[1:])):
        edge = edges[u,v][0]
        if u.startswith('J'):
            choices = graph.branches_seen(u,graph.dir(edge))
            print(u, next((side for side,e in choices.items() if e==edge),'merge'))
        elif u.startswith('N') and idx and r[idx-1] != 'D08':
            print(u,'T자 지선 무시, 본선 유지')
    if a.distance_mm is not None:
        print('추정 구간 및 좌표 mm',estimate(r,a.distance_mm))
    if a.events:
        log_summary(a.events,r)
    groups = keys(r)
    records = []
    if samples.exists():
        with samples.open(encoding='utf-8') as f:
            records = [json.loads(s) for s in f if s.strip()]
    profile = [cfg['map_id'],cfg['robot'],cfg['tilt_ticks']]
    if a.record:
        require(a.record in groups and a.run and a.run.strip(), '해당 경로와 실측 회차 --run 필요')
        k = groups[a.record]
        require(all(x is not None and math.isfinite(x) for x in (a.used_mm,a.short_mm)),
                '--used-mm 와 --short-mm 필요')
        adj = a.used_mm+a.short_mm
        require(a.used_mm >= 0 and adj >= 0, '음수 전진 거리는 적용 불가')
        if a.record=='tee':
            require(0<a.used_mm<graph.spur_length('D08') and 0<adj<graph.spur_length('D08'),
                    'D08 지선 범위 초과. 기준선과 거리 재측정 필요')
        elif k=='stop:N08>N05':
            require(max(a.used_mm, adj)<=150, 'N05 첫 보정 범위 150mm 초과. 거리 재측정 필요')
        require(not any(x['run']==a.run and x['key']==k and x['profile']==profile for x in records),
                '같은 회차 중복')
        item = dict(profile=profile,run=a.run,key=k,used_mm=a.used_mm,short_mm=a.short_mm,
                    suggested_mm=adj)
        with samples.open('a', encoding='utf-8') as f:
            f.write(json.dumps(item)+'\n')
        records.append(item)
    for kind,k in groups.items():
        values = [x['suggested_mm'] for x in records if x['profile']==profile and x['key']==k]
        if values:
            print(k,'실측',len(values),'건, 보정 제안 mm',round(statistics.median(values),1))
        else:
            print(k,'미보정', '기존 시험 입력 125mm, 회전 도달 기록 없음'
                  if kind=='tee' and k.endswith(':right') else '')

if __name__=='__main__':
    try:
        main()
    except (ValueError, OSError, KeyError) as error:
        sys.exit(str(error))
