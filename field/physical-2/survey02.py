"""2호기 외곽 순회. 도착 확인과 다음 출발 동의는 별도 입력이다."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import fcntl


LIGHT_VERSION = 'adaptive-2'
# 보통 본선은 42~49px, 반사와 굴곡이 있는 조향 줄은 폭이 더 크게 변한다.
# 이 범위는 실제 양쪽 경계가 이어지는 320x240 조향 영상에만 사용한다.
TAPE_MIN,TAPE_MAX = 24,74


def light_view(an, previous, width=None, right_merge=False):
    """매 프레임의 밝기와 채도 대비로 조향용 선을 잰다. 색·분기 관측 원본은 보존한다."""
    from copy import copy
    import numpy as np
    from agv.linecam import _runs
    if (an.hsv is None or (an.w,an.h,an.ctrl_idx)!=(320,240,10)
            or len(an.raw_all)!=14 or len(an.rows)!=14 or an.mat_v is None):
        return an
    # 2호기 758틱에서 얻은 폭·명암 범위다. 1호기는 514틱에서 별도 확인한다.
    # 화면 전체를 밝히면 패치 색과 분기 개수까지 바뀐다. 실제 조향 줄만 3행씩
    # 읽고, 각 줄의 밝은 바닥과 테이프 바로 양옆의 대비를 따로 확인한다.
    ys=np.asarray([y for y,_ in an.rows[6:]])
    p=np.median(an.hsv[ys[:,None]+np.arange(-1,2)],axis=1)
    h,s,v=p.transpose(2,0,1)
    if v.mean()<50:
        return an
    floor=np.percentile(v,75,axis=1)
    ceiling=np.clip(.74*floor,48.,144.)
    # 어두운 유색 패치와 검은 테이프의 밝기는 겹칠 수 있어 채도도 함께 본다.
    dark=(s<=46)&(v<ceiling[:,None])
    ref=160. if previous is None else float(previous)
    lw=float(width or 0.)
    merge=(right_merge and previous is not None and 185<=ref<=255 and 40<=lw<=64)
    if merge:
        # J03 합류에서는 왼쪽에서 합쳐지는 선 때문에 폭이 두 배를 넘는다.
        # E14 우회전 완료, 전방 보라, 오른쪽 실측 경계가 모두 있을 때만 사용.
        ahead=an.hsv[60:175:3,200::3]
        merge=np.mean((ahead[:,:,0]>=119)&(ahead[:,:,0]<=146)&
                      (ahead[:,:,1]>=55)&(ahead[:,:,2]>=50))>=.12
    groups=[]
    edges=[]
    for k in range(len(ys)):
        i=k+6
        candidates=[]
        ends=[]
        for l,r in _runs(dark[k],3):
            span=r-l+1
            if span<TAPE_MIN or l<10 or r>309 or dark[k,l:r+1].mean()<.88:
                continue
            x=(l+r)*.5
            right=slice(r+2,r+10)
            if merge and i>=8 and span>=.85*lw and abs(r-ref-.5*(lw-1))<=30:
                core=slice(r-int(.66*lw),r-2)
                violet=((h[k,right]>=119)&(h[k,right]<=146)&(s[k,right]>=53)&(v[k,right]>=50))
                if (dark[k,core].mean()>=.9 and
                        (np.median(v[k,right])-np.median(v[k,core])>=28 or violet.mean()>=.625)):
                    ends.append((i,l,r))
            if span>TAPE_MAX or abs(x-ref)>38 or (32<=lw<=64 and not .53*lw<=span<=1.70*lw):
                continue
            core=slice(l+3,r-2)
            base=np.median(v[k,core])
            sat=np.median(s[k,core])
            def shoulder(section):
                other=np.median(v[k,section])
                color=np.median(s[k,section])
                return ((other-base>=max(20.,.25*other) and other>=70) or
                        (color>=60 and color-sat>=30 and other>=50))
            if not shoulder(slice(l-9,l-1)) or not shoulder(right):
                continue
            # 가로선이나 다른 갈래를 지워서 새 길을 만들지 않는다.
            row=an.raw_all[i]
            if any((a<l-6 or b>r+6) and b-a+1>=16 for a,b in row):
                continue
            support=sum(max(0,min(b,r)-max(a,l)+1) for a,b in row)
            # 170852 89번은 테이프 V=82, 원본 임계값 79라서 검정 검출이 2줄만
            # 남았다. 반사된 테이프는 양쪽의 밝은 바닥 및 급한 경계로도 검증한다.
            delta=max(24.,.21*floor[k])
            edge_delta=max(16.,.125*floor[k])
            strong=(min(np.median(v[k,l-9:l-1]),np.median(v[k,r+2:r+10]))>=max(78.,base+delta)
                    and dark[k,l:r+1].mean()>=.96
                    and v[k,l-3]-v[k,l+3]>=edge_delta and v[k,r+3]-v[k,r-3]>=edge_delta)
            candidates.append((i,l,r,support>=.35*span,strong))
        if len(ends)==1:
            edges.append(ends[0])
        if len(candidates)==1:
            pt=candidates[0]
            if (not groups or groups[-1][-1][0]!=i-1
                    or max(abs(pt[j]-groups[-1][-1][j]) for j in (1,2))>12):
                groups.append([])
            groups[-1].append(pt)
    mode='contrast'
    bands=[]
    if (merge and len(edges)==6 and sum(r-l+1>=1.65*lw for _,l,r in edges)>=2
            and all(-14<=b[2]-a[2]<=4 for a,b in zip(edges,edges[1:]))
            and 5<=edges[0][2]-edges[-1][2]<=50
            and abs(edges[2][2]-.5*(lw-1)-ref)<=15):
        mode='J03_right_edge'
        bands=[(i,max(l,r+1-int(round(lw))),r) for i,l,r in edges]
    else:
        for chain in groups:
            # 원본의 검정 임계값에 의존하지 않는 보조 판정. 이전의 신뢰한 위치가 있고
            # 아래 6줄 모두 같은 폭의 한 띠여야 한다. 분기·색 패치에는 적용하지 않는다.
            near=[pt for pt in chain if pt[0]>=8]
            clear=(previous is not None and len(near)==6 and max(an.patch_fracs.values())<.06
                   and all(pt[4] for pt in near)
                   and max(pt[2]-pt[1] for pt in near)-min(pt[2]-pt[1] for pt in near)<=12
                   and abs(.5*(near[2][1]+near[2][2])-ref)<=12)
            if (len(chain)>=5 and chain[0][0]<=9 and chain[-1][0]>=11
                    and (sum(pt[3] for pt in chain)>=3 or clear)):
                if clear and sum(pt[3] for pt in chain)<3:
                    mode='two_edges'
                    chain=near
                bands=[pt[:3] for pt in chain]
                break
    if not bands:
        return an
    _,l,r=next(pt for pt in bands if pt[0]==10)
    if abs(.5*(l+r)-ref)>(30 if previous is None else 18):
        return an
    # 이미 올바른 띠는 유지한다. 선이 끊어진 뒤 이전 좌표나 명령을 재생하지 않는다.
    if mode=='contrast' and all(any(abs(a-l)<=3 and abs(b-r)<=3 for a,b in an.raw_all[i])
                                for i,l,r in bands):
        return an
    view=copy(an)
    view.raw,view.raw_all=list(an.raw),list(an.raw_all)
    view.rows,view.widths=list(an.rows),list(an.widths)
    for i,a,b in bands:
        keep=[] if mode=='J03_right_edge' else [(u,w) for u,w in an.raw_all[i] if w<a-3 or u>b+3]
        row=sorted(keep+[(a,b)])
        view.raw[i]=view.raw_all[i]=row
        view.rows[i]=(an.rows[i][0],[(u+w)*.5 for u,w in row])
        view.widths[i]=[float(w-u+1) for u,w in row]
    view.stem=None
    view.light=dict(method=mode,rows=len(bands),x=(l+r)*.5,width=r-l+1)
    return view


def origin(an, color, patch, purple_evidence, orange_start_view):
    # 출발 패치의 T자는 지나가되, 출발색과 실제 세로선이 함께 잡힐 때만 출발한다.
    if an.hsv is None or an.w != 320 or an.h != 240:
        return None
    if color == 'purple':
        frac, stem = purple_evidence(an, patch, True)
        an.patch_fracs[color] = frac
        if stem and frac >= patch['on_frac']:
            x = sum(stem[1])*.5
            return x if abs(x-an.w*.5) <= 40 else None
    if color == 'orange':
        an = orange_start_view(an, launch_min=patch['on_frac'])
    frac = an.patch_fracs.get(color,0.)
    if frac < patch['on_frac'] or max(an.patch_fracs.values()) != frac:
        return None
    if hasattr(an,'n01_upper_points'):
        return sum(an.n01_upper_points)/len(an.n01_upper_points)
    points = []
    for i in range(an.ctrl_idx-4, min(len(an.rows),an.ctrl_idx+4)):
        xs = [x for x,w in zip(an.rows[i][1],an.widths[i])
              if abs(x-an.w*.5) <= 40 and 10 <= w <= .25*an.w]
        if len(xs) != 1:
            points = []
            continue
        if points and abs(xs[0]-points[-1]) > 15:
            points = []
        points.append(xs[0])
        if len(points)>=3 and max(points)-min(points)<=24:
            return sum(points[-3:])/3
    return None


def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))


def save(p,obj):
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8')
    tmp.replace(p)


def stopped_at(home, node, via, placed_e14=False):
    # 작업자가 패치 위 정차를 확인한 직전 주행만 사용한다. 노드 도착 로그만으로 출발하지 않는다.
    book = home/'visits-02.json'
    if not book.is_file():
        return None
    data = read(book)
    if (data['robot'] != 'physical-2' or data['map'] != read(home/'full-map02.json')['map_sha256']
            or not data['visits']):
        return None
    last = data['visits'][-1]
    run = max((p for p in (home/'survey-runs').glob('*-arrive/events.jsonl')
               if p.stat().st_size or not (p.parent/'origin.png').is_file()),default=None)
    if placed_e14 and (node,via)==('N06','J06'):
        # E14는 작업자가 노랑 중앙에 빨강 방향으로 놓는다. 이전 중앙 정차는
        # 선 위치 비교에만 쓰고 거리와 조향은 새로 측정한다.
        last=next((v for v in reversed(data['visits']) if v['goal']=='N06'
                   and v.get('center') and v.get('physical_confirmation')=='center'
                   and v.get('route')==['N08','N06'] and v.get('camera_ticks')==758),None)
        if not last or Path(last['run']).name!=last['run']:
            return None
        run=home/'survey-runs'/last['run']/'events.jsonl'
        if not run.is_file():
            return None
    if (not run or last['run'] != run.parent.name or last['goal'] != node
            or last.get('camera_ticks') != 758):
        return None
    events = [json.loads(s) for s in run.read_text(encoding='utf-8').splitlines()]
    end = events[-1]
    loc = end.get('explorer') or {}
    where = loc.get('where') or {}
    field_center=(end.get('reason')=='survey_extra_unconfirmed' and last.get('center')
                  and last.get('stop')==end['reason'] and last.get('physical_confirmation')=='center'
                  and any(e.get('msg')=='survey_extra_start' and e.get('node')==node for e in events))
    if (events[0].get('robot')!='physical-2' or end.get('type')!='end'
            or (not field_center and end.get('reason') not in ('nav_arrived','N05_green_clear','N03_red_clear'))
            or any(e['type']=='gap' for e in events) or loc.get('relocalized')!=0
            or where.get('last_node')!=node or where.get('next_node')!=via or not where.get('known')):
        return None
    tail = (run.parent/'steering.jsonl').read_text(encoding='utf-8').splitlines()[-3:]
    for line in reversed(tail):
        r = json.loads(line)
        d = r.get('decision') or {}
        if (not r.get('split') and not r['lost_s'] and not d.get('uncertain')
                and d.get('target') is not None and r.get('patch') is None):
            return d['target']
    return None


def departure_x(an, previous, reflect=False, placed_e14=False):
    # 정차 때 색이 이미 카메라 아래로 빠진 경우만. 현재 본선과 정차 사진이 일치해야 한다.
    if (previous is None or an.w!=320 or an.h!=240 or an.hsv is None
            or max(an.patch_fracs.values()) >= .06 or an.hsv[:,:,2].mean() < 65):
        return None
    if placed_e14:
        # 수동 배치한 N06의 선은 161547 사진에서 x=179, 직전 자동 정차는 147.5.
        # 이전 명령을 재생하지 않고 현재 하단 5줄의 단일 본선으로 다시 맞춘다.
        rows=an.raw_all[8:13]
        if len(rows)==5 and all(len(row)==1 and 30<=row[0][1]-row[0][0]+1<=61 for row in rows):
            xs=[sum(row[0])*.5 for row in rows]
            if (abs(xs[2]-160)<=30 and abs(xs[2]-previous)<=43 and max(xs)-min(xs)<=12
                    and all(abs(a-b)<=6 for a,b in zip(xs,xs[1:]))):
                return xs[2]
    if previous>=198:
        band=e6_view(an)
        if band is not None and abs(band.rows[10][1][0]-previous)<=16:
            x=band.rows[band.ctrl_idx][1][0]
            if abs(x-160)<=64:
                return x
    clear=shadow_lane(an,previous,reflect)
    if clear is not None:
        an=clear
    xs=[]
    for row in an.raw_all[an.ctrl_idx-2:an.ctrl_idx+3]:
        # N07 정차/재출발 사진 모두 x=0~8에 그림자가 있었다.
        # 직전 정차선이 중앙일 때만 화면 끝의 짧은 조각을 제외한다.
        if abs(previous-160)<=25:
            row=[(a,b) for a,b in row if not (a<=1 and b<=16)]
        if len(row)!=1:
            return None
        l,r=row[0]
        x=(l+r)*.5
        if not (1<l<r<an.w-2 and .065*an.w<=r-l+1<=.26*an.w and
                (not xs or abs(x-xs[-1])<=.04*an.w)):
            return None
        xs.append(x)
    if len(xs)==5 and abs(xs[2]-previous)<=.055*an.w and abs(xs[2]-an.w/2)<=.20*an.w:
        return xs[2]


def shadow_lane(an,previous,reflect=False):
    # 빨강 정차 사진에서 팔 그림자의 V는 65~85, 본선은 30~45였다.
    # 기존 선 근처의 어두운 세로 띠 양쪽이 모두 밝고 6줄 연속일 때만 쓴다.
    from agv.linecam import _runs
    from copy import copy
    import numpy as np
    if (previous is None or abs(previous-160)>68 or an.ctrl_idx!=10
            or an.hsv is None or max(an.patch_fracs.values())>=.06):
        return None
    view=copy(an)
    view.raw,view.raw_all=list(an.raw),list(an.raw_all)
    view.rows,view.widths=list(an.rows),list(an.widths)
    centers=[]
    for i in range(8,14):
        y=an.rows[i][0]
        v=np.median(an.hsv[y-1:y+2,:,2],axis=0)
        # N02 출구에서는 테이프의 위쪽이 V 55~68이다. 좌측 그림자가
        # 겹쳐도 이전 정차 축과 이어지는 띠 하나만 밝기 차이로 구분한다.
        curve=previous>196
        # N01 정차 후 E1 출발 사진의 테이프는 반사로 V 73~96, 양옆은 150 이상.
        # 좌측 맨 끝 그림자(0~21px)와 분리된 중앙 세로선 6줄만 비교한다.
        if reflect:
            if abs(previous-160)>25:
                return None
            runs=[(l,r) for l,r in _runs(v<112,4) if r-l+1>=14 and r>24]
            if len(runs)!=1:
                return None
        else:
            runs=[(l,r) for l,r in _runs(v<(77 if curve else 56),4) if r-l+1>=14]
        near=[(l,r) for l,r in runs if abs((l+r)*.5-previous)<=(26 if curve else 15)]
        if len(near)!=1:
            return None
        l,r=near[0]
        x=(l+r)*.5
        if not TAPE_MIN<=r-l+1<=TAPE_MAX or any(np.median(v[a:b+1])<np.median(v[l:r+1])+17
                                    for a,b in runs if (a,b)!=(l,r)):
            return None
        if min(np.median(v[l-11:l-3]),np.median(v[r+4:r+12]))-np.median(v[l+3:r-2])<(38 if reflect else 17):
            return None
        centers.append(x)
        view.raw[i]=view.raw_all[i]=[(l,r)]
        view.rows[i]=(y,[x])
        view.widths[i]=[float(r-l+1)]
    if (max(centers)-min(centers)<=(30 if curve else 12)
            and all(abs(a-b)<=10 for a,b in zip(centers,centers[1:]))):
        view.stem=None
        return view

def e6_view(an):
    # E6 오른쪽 커브. 150814 기록의 반사부는 V 85~90, 양옆 바닥은 140 이상.
    # 양쪽 경계와 6줄 연결이 실제로 보일 때만 이 프레임의 본선을 복원한다.
    from copy import copy
    from agv.linecam import _runs
    import numpy as np
    if (an.hsv is None or an.w!=320 or an.h!=240 or an.ctrl_idx!=10
            or max(an.patch_fracs.values())>=.06):
        return None
    bands=[]
    for i in range(8,14):
        y=an.rows[i][0]
        v=np.median(an.hsv[y-1:y+2,:,2],axis=0)
        # 왼쪽 팔 그림자가 행 전체의 중앙값을 내린다. 오른쪽 밝은 바닥을
        # 기준으로 잡고 양옆 바닥보다 어두운 띠만 남긴 뒤 개수를 검사한다.
        local=np.percentile(v[120:],75)
        threshold=min(144.,.76*local)
        runs=[]
        for l,r in _runs(v<threshold,4):
            if not (12<=l<r<=310 and TAPE_MIN<=r-l+1<=TAPE_MAX):
                continue
            floor=min(np.median(v[l-9:l-2]),np.median(v[r+3:r+10]))
            if floor>=max(78.,.60*local) and floor-np.median(v[l+2:r-1])>=max(24.,.19*local):
                runs.append((l,r))
        if len(runs)!=1:
            return None
        l,r=runs[0]
        if bands and max(abs(l-bands[-1][0]),abs(r-bands[-1][1]))>13:
            return None
        bands.append((l,r))
    if not (4<=sum(bands[0])-sum(bands[-1])<=100):
        return None
    view=copy(an)
    view.raw,view.raw_all=list(an.raw),list(an.raw_all)
    view.rows,view.widths=list(an.rows),list(an.widths)
    for i,(l,r) in enumerate(bands,8):
        view.raw[i]=view.raw_all[i]=[(l,r)]
        view.rows[i]=(an.rows[i][0],[(l+r)*.5])
        view.widths[i]=[float(r-l+1)]
    view.ctrl_idx=13 if sum(bands[4])*.5>245 else 12 if sum(bands[2])*.5>235 else 11 if sum(bands[2])*.5>210 else 10
    view.stem=None
    return view


def e6_last(home):
    import cv2
    from types import SimpleNamespace
    f=max((p for p in (home/'survey-runs').glob('*-arrive/events.jsonl') if p.stat().st_size),default=None)
    if not f:
        raise ValueError('Missing E6 stop')
    e=[json.loads(s) for s in f.read_text(encoding='utf-8').splitlines()]
    state=e[-1].get('explorer') or {}
    loc=state.get('where') or {}
    if not (e[0]['robot']=='physical-2' and e[-1].get('reason')=='line_lost'
            and loc.get('edge')=='E6' and loc.get('last_node')=='N08' and loc.get('next_node')=='N06'
            and loc.get('known') and state.get('relocalized')==0 and state.get('final')=='N06'
            and read(f.parent/'arrive-plan.json')['tilt_ticks']==758
            and read(home/'visits-02.json')['visits'][-1]['goal']=='N08'):
        raise ValueError('Check last E6 stop')
    row=json.loads((f.parent/'steering.jsonl').read_text().splitlines()[-1])
    if row['split'] or row['patch'] or not row['lost_s']:
        raise ValueError('E6 not an isolated curve')
    photo=cv2.imread(str(f.parent/'steering-frames'/('%06d.png'%row['frame'])))
    if photo is None or photo.shape[:2]!=(240,320):
        raise ValueError('E6 stopped photo missing')
    last=SimpleNamespace(hsv=cv2.cvtColor(photo,cv2.COLOR_BGR2HSV),h=240,w=320,
                         raw=row['raw_all'],raw_all=row['raw_all'],rows=row['rows'],widths=row['widths'],
                         ctrl_idx=row['ctrl_idx'],patch_fracs=row['patch_fracs'])
    measured=e6_view(last)
    if measured is None:
        raise ValueError('E6 stopped stripe unconfirmed')
    spent=read(f.parent/'arrive-plan.json').get('spent_odo',0)+e[-1]['odo_mm']
    return f.parent.name,[r[1][0] for r in measured.rows[-2:]],spent


def e6_start(an,ref):
    view=e6_view(an)
    if view is not None and all(abs(r[1][0]-x)<=18 for r,x in zip(view.rows[-2:],ref)):
        x=view.rows[view.ctrl_idx][1][0]
        if 195<=x<=252:
            return x


def e11_stop(home):
    f=max(p for p in (home/'survey-runs').glob('*-arrive/events.jsonl') if p.stat().st_size)
    e=[json.loads(s) for s in f.read_text().splitlines()]
    p=read(f.parent/'arrive-plan.json')
    loc=e[-1]['explorer']['where']
    row=json.loads((f.parent/'steering.jsonl').read_text().splitlines()[-1])
    if (f.parent.name!='20261223-153507-arrive' or p['route']!=['N02','N07']
            or p.get('resume_from')!='20261223-152920-arrive' or p['tilt_ticks']!=758
            or e[0]['robot']!='physical-2' or e[-1]['odo_mm']!=0
            or e[-1]['reason']!='E11_line_unconfirmed' or e[-1]['explorer']['relocalized']
            or not loc['known'] or (loc['last_node'],loc['edge'],loc['next_node'])!=('N02','E11','N07')
            or row['patch'] or row['split'] or row['lost_s'] or row['left'] or row['right']
            or row['decision']['mode']!='E11_align' or row['decision']['target']!=264
            or read(home/'visits-02.json')['visits'][-1]['goal']!='N02'):
        raise ValueError('check E11 stop before resuming')
    return f.parent.name,sum(row['raw_all'][-1][-1])*.5,p['spent_odo']


def e11_lane(an,ref=None):
    # E11 정지 사진은 조향 행 우측이 잘려도 하단 두 행에는 테이프 양 끝이 보인다.
    # 과거 좌표로 구동하지 않고 지금 보이는 4행의 연결과 양옆 대비를 검사한다.
    import numpy as np
    from agv.linecam import _runs
    if (an.hsv is None or an.w!=320 or an.h!=240 or an.ctrl_idx!=10
            or max(an.patch_fracs.values())>=.06 or an.hsv[:,:,2].mean()<65):
        return None
    xs=[]
    for i in range(10,14):
        y=an.rows[i][0]
        v=np.median(an.hsv[y-1:y+2,:,2],axis=0)
        runs=[(l,r) for l,r in _runs(v<92,4) if r>=110 and r-l+1>=16]
        if len(runs)!=1:
            return None
        l,r=runs[0]
        if l<100 or not 22<=r-l+1<=68 or (i>=12 and r>315):
            return None
        dark=np.median(v[l+3:r-2])
        if np.median(v[l-10:l-2])-dark<30 or (r<=315 and np.median(v[r+2:r+9])-dark<30):
            return None
        x=.5*(l+r)
        if xs and abs(xs[-1]-x)>14:
            return None
        xs.append(x)
    if ref is not None and (abs(xs[-1]-ref)>18 or abs(xs[0]-264)>20):
        return None
    if -16<=xs[0]-xs[-1]<=38:
        return xs[0],xs[-1]


E14_SAMPLE = '20261223-163600-arrive'
E14_TAIL = '20261223-164905-arrive'


def e14_purple_view(an,old):
    # 164341 427프레임. 왼쪽 T 가로선과 본선이 붙어 아래쪽이 넓어지고
    # 반사 때문에 밝기만으로는 위쪽 본선이 끊겼다. 보라 사이의 저채도 띠를
    # 현재 영상에서 다시 잰다. 분기 검출용 원본과 다른 노드에는 반영하지 않는다.
    if (old is None or an.w!=320 or an.h!=240 or an.ctrl_idx!=10 or an.hsv is None
            or len(an.raw)!=14 or an.patch_fracs['purple']<.10
            or any(v>=.06 for k,v in an.patch_fracs.items() if k!='purple')):
        return an
    import numpy as np
    from agv.linecam import _runs
    from copy import copy
    ys=np.asarray([y for y,_ in an.rows])
    pixels=np.median(an.hsv[ys[:,None]+np.arange(-1,2)],axis=1)
    # 164905 프레임 450의 x=273~319는 어두운 보라(H129 S84 V86).
    # 같은 프레임의 본선은 저채도다. 구간 전체가 보라일 때만 조향 후보에서 뺀다.
    hue,sat,val=pixels.transpose(2,0,1)
    violet=(hue>=119)&(hue<=146)&(sat>=55)&(val>=50)
    view=copy(an)
    view.raw=[[(a,b) for a,b in runs if violet[i,a:b+1].mean()<.85]
              for i,runs in enumerate(an.raw)]
    paths=[]
    chain=[]
    for i,row in enumerate(pixels):
        h,s,v=row.T
        purple=(h>=119)&(h<=146)&(s>=40)&(v>=50)
        found=[]
        for l,r in _runs((s<=49)&(v<=166),2):
            x=(l+r)*.5
            if (not 24<=r-l+1<=68 or abs(x-old)>34 or l<12 or r>307
                    or min(purple[l-12:l].mean(),purple[r+1:r+13].mean())<.65):
                continue
            if min(np.median(s[l-12:l]),np.median(s[r+1:r+13]))-np.median(s[l:r+1])>=20:
                found.append((l,r))
        if len(found)!=1:
            chain=[]
            continue
        l,r=found[0]
        if not chain or max(abs(l-chain[-1][1]),abs(r-chain[-1][2]))>9:
            chain=[]
            paths.append(chain)
        chain.append((i,l,r))
    valid=[c for c in paths if len(c)>=5 and c[-1][0]>=6 and c[0][0]<=9]
    if len(valid)!=1:
        return view
    i,l,r=min(valid[0],key=lambda b:abs(b[0]-an.ctrl_idx))
    if abs(.5*(l+r)-old)>22:
        return view
    for j,a,b in valid[0]:
        # 다른 띠는 보존하고 실측 테이프와 겹치는 조각만 합친다.
        view.raw[j]=sorted([(u,v) for u,v in view.raw[j] if v<a or u>b]+[(a,b)])
    view.stem=(i,(l,r))
    return view


def e14_reference(home):
    # 2호기 N06→N04, 바닥 수정 후 현장 확인한 정차 장면. 과거 모터 출력은 재생하지 않는다.
    from collections import deque
    d=home/'survey-runs'/E14_TAIL
    plan=read(d/'arrive-plan.json')
    events=[json.loads(s) for s in (d/'events.jsonl').read_text(encoding='utf-8').splitlines()]
    with (d/'steering.jsonl').open(encoding='utf-8') as f:
        row=json.loads(deque(f,maxlen=1)[0])
    end=events[-1]
    approach=next(t for t in events if t.get('msg')=='survey_approach' and t.get('node')=='N04')
    delay=end['ts']-approach['ts']
    if (plan['route']!=['N06','J06','J03','N04'] or plan['tilt_ticks']!=758
            or plan.get('inner_edge')!='E14' or events[0]['robot']!='physical-2'
            or end['type']!='end' or end['reason']!='E14_N04_stripe_unconfirmed' or not .8<=delay<=.95
            or end['explorer']['where']['last_node']!='N04' or end['explorer']['relocalized']
            or row['frame']!=450 or row['patch']!='purple' or row['left'] or row['right']
            or row['patch_fracs']['purple']<.60):
        raise ValueError('E14 stop reference mismatch')
    a,b=row['raw_all'][10][0]
    return dict(run=E14_TAIL,approach_s=round(delay,3),width=b-a+1,
                purple=row['patch_fracs']['purple'],seconds=1.50)


def e14_stripe(an,old,ref):
    # 165215에서 맨 아래 3줄은 그림자와 붙고 조향점과 그 위에는 띠가 계속 보였다.
    # 같은 화면에서 조향점 앞쪽 6줄의 위치·폭이 이어지는지 확인한다.
    if (old is None or an.w!=320 or an.h!=240 or an.ctrl_idx!=10 or len(an.raw)!=14
            or any(v>=.06 for k,v in an.patch_fracs.items() if k!='purple')):
        return None
    pts=[]
    for row in an.raw[5:11]:
        bands=[(a,b) for a,b in row if b-a+1>=.50*ref['width']]
        if len(bands)!=1:
            return None
        l,r=bands[0]
        x=(l+r)*.5
        width=r-l+1
        if (not 26<=width<=68 or abs(x-160)>60
                or (pts and (abs(x-pts[-1][0])>7 or abs(width-pts[-1][1])>18))):
            return None
        pts.append((x,width))
    x,width=pts[-1]
    if abs(x-old)<=12 and abs(width-ref['width'])<=11:
        return x,width


class PatchStop:
    # 외곽은 최대 1초, 지정한 E14만 최대 1.5초. 영상 지연 시에도 정지한다.
    def __init__(self,base,e14_once=False):
        import threading
        self.driver=base.driver
        self.base=base
        self.lock=threading.Lock()
        self.timer=None
        self.until=None
        self.stopped_at=None
        self.limit=1.50 if e14_once else 1.0

    def begin(self,seconds):
        import threading
        if self.until is not None or not 0<seconds<=self.limit:
            raise ValueError('invalid arrival timer')
        self.began=time.monotonic()
        self.until=self.began+seconds
        self.timer=threading.Timer(max(0.,self.until-time.monotonic()),self.stop)
        self.timer.start()

    def stop(self):
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
                if self.stopped_at is None:
                    self.stopped_at=time.monotonic()
            self.base.stop()

    def set(self,l,r):
        with self.lock:
            if self.stopped_at is not None or (self.until is not None and time.monotonic()>=self.until):
                if self.stopped_at is None:
                    self.stopped_at=time.monotonic()
                self.base.stop()
                return
            self.base.set(l,r)


class E11Motors:
    limit_s=1.90
    # 영상 읽기가 밀려도 회전 출력은 별도 타이머로 끊는다. 한 번만 허용한다.
    def __init__(self,motors,armed=True):
        import threading
        self.driver=motors.driver
        self.motors=motors
        self.armed=armed
        self.label='E11' if armed else 'E14'
        self.lock=threading.Lock()
        self.timer=None
        self.deadline=None
        self.expired=False
        self.done=False

    def expire(self):
        with self.lock:
            if not self.done:
                self.expired=True
                self.motors.stop()

    def stop(self):
        with self.lock:
            self.motors.stop()
            if self.timer:
                if not self.done and time.monotonic()>=self.deadline:
                    self.expired=True
                self.done=True
                self.timer.cancel()

    def set(self,l,r):
        import threading
        if not l and not r:
            self.stop()
            return
        with self.lock:
            if not self.armed:
                self.motors.set(l,r)
                return
            if self.expired:
                self.motors.stop()
                raise RuntimeError(self.label+' timeout')
            if not self.done:
                if not (0<l<=.22 and r==-l):
                    self.motors.stop()
                    raise RuntimeError(self.label+' pivot output')
                if not self.timer:
                    self.deadline=time.monotonic()+self.limit_s
                    self.timer=threading.Timer(self.limit_s,self.expire)
                    self.timer.start()
                if time.monotonic()>=self.deadline:
                    self.expired=True
                    self.motors.stop()
                    raise RuntimeError(self.label+' timeout')
            self.motors.set(l,r)


def right_bend(an,x):
    # J06에서 회전이 끝나면 조향점은 중앙이어도 먼 쪽은 오른쪽으로 휜다.
    # 현재 오른쪽 선과 이어지는 3줄 이상으로만 방향을 보정한다.
    if x is None or an.ctrl_idx!=10 or max(an.patch_fracs.values())>=.06:
        return 0.
    prev=x
    count=0
    for row in reversed(an.raw_all[4:11]):
        if len(row)!=2:
            break
        (a,b),(l,r)=row
        c=(l+r)*.5
        if not (l-b>=7 and 18<=r-l+1<=65 and r<318 and -6<=c-prev<=13):
            break
        prev=c
        count+=1
    return min(28.,max(0.,prev-x)) if count>=3 else 0.


def inner_pair(an,old):
    # 161708의 분기 첫 장은 보정 전 오른쪽 띠가 229.5→226.5→223.5→218로 이어진다.
    if (old is None or an.w!=320 or an.h!=240 or an.ctrl_idx!=10
            or max(an.patch_fracs.values())>=.06):
        return False
    prev=None
    for row in an.raw_all[7:11]:
        if len(row)!=2:
            return False
        (a,b),(c,d)=row
        x,y=.5*(a+b),.5*(c+d)
        if (a<=1 or d>=318 or not 19<=b-a+1<=67 or not 14<=d-c+1<=67
                or c-b<12 or (prev and max(abs(x-prev[0]),abs(y-prev[1]))>13)):
            return False
        prev=x,y
    return prev is not None and abs(y-old)<=25 and y-x>=55


def inner_right(an,old):
    # J06 161217의 89번째 화면. 반사된 오른쪽 띠의 밝기 76~97이
    # 전역 기준 73을 넘는다. 양옆 바닥과 대비가 있는 연속 4줄만 다시 잰다.
    from copy import copy
    from agv.linecam import _runs
    import numpy as np
    if (an.hsv is None or an.w!=320 or an.h!=240 or an.ctrl_idx!=10
            or old is None or old<190 or max(an.patch_fracs.values())>=.06):
        return an
    stripe=[]
    for i in range(8,12):
        y=an.rows[i][0]
        v=np.median(an.hsv[y-1:y+2,:,2],axis=0)
        threshold=min(108.,.56*np.percentile(v,90))
        bands=[]
        for l,r in _runs(v<threshold,4):
            x=.5*(l+r)
            if not (115<l<r<=310 and 27<=r-l+1<=67 and abs(x-old)<=43):
                continue
            floor=min(np.median(v[l-9:l-2]),np.median(v[r+3:r+10]))
            if floor>=105 and floor-np.median(v[l+2:r-1])>=28:
                bands.append((x,r-l+1))
        if len(bands)!=1:
            return an
        x,w=bands[0]
        if stripe and (abs(x-stripe[-1][0])>13 or abs(w-stripe[-1][1])>12):
            return an
        stripe.append((x,w))
    if abs(stripe[2][0]-old)>30:
        return an
    view=copy(an)
    view.rows,view.widths=list(an.rows),list(an.widths)
    for i,(x,w) in enumerate(stripe,8):
        # 왼쪽 실측은 보존한다. 실제로 보이지 않는 출구를 만들어내지 않는다.
        other=[(c,b) for c,b in zip(an.rows[i][1],an.widths[i]) if abs(c-x)>w*.5+5]
        if len(other)>1 or any(c>=x-w for c,b in other):
            return an
        view.rows[i]=(an.rows[i][0],[c for c,b in other]+[x])
        view.widths[i]=[b for c,b in other]+[w]
    return view


def split_main(rows, previous):
    # J06·J02 왼쪽 직진 본선. 오른쪽 지선은 화면 오른쪽으로 빠질 때만 허용.
    if len(rows)!=14 or previous is None:
        return None
    xs=[]
    for row in rows[6:]:
        if len(row) not in (1,2) or (len(row)==2 and row[1][0]<265):
            return None
        l,r=row[0]
        x=.5*(l+r)
        if not (22<=r-l+1<=70 and abs(x-160)<=33 and abs(x-previous)<=18):
            return None
        xs.append(x)
    if max(xs)-min(xs)<=16:
        return xs[4]


def split_stop(home,path):
    f=max(p for p in (home/'survey-runs').glob('*-arrive/events.jsonl') if p.stat().st_size)
    e=[json.loads(s) for s in f.read_text(encoding='utf-8').splitlines()]
    loc=e[-1]['explorer']['where']
    plan=read(f.parent/'arrive-plan.json')
    tail=[json.loads(s) for s in (f.parent/'steering.jsonl').read_text().splitlines()[-3:]]
    if (plan['route']!=path or plan.get('resume') or plan['tilt_ticks']!=758
            or e[0]['robot']!='physical-2' or e[-1]['reason']!='line_lost'
            or not loc['known'] or loc['last_node']!=path[0] or loc['next_node']!=path[1]
            or e[-1]['explorer']['relocalized'] or read(home/'visits-02.json')['visits'][-1]['goal']!=path[0]
            or not any(t.get('msg')=='nav_choice' and t['choice']=='left' for t in e)
            or len(tail)!=3 or any(t['patch'] or not t['split'] or t['choice']!='left' for t in tail)
            or not any(len(t['raw_all'][10])==2 for t in tail)):
        raise ValueError('check fork history')
    x=split_main(tail[-1]['raw_all'],tail[-1]['decision']['previous'])
    if x is None:
        raise ValueError('no straight lane at stop')
    return f.parent.name,x,e[-1]['odo_mm']


def split_start(an,x):
    if max(an.patch_fracs.values())<.06 and an.hsv[:,:,2].mean()>=65:
        return split_main(an.raw_all,x)


def yellow_guide(rows,ref):
    # N06 왼쪽 T와 팔 그림자가 겹치는 동안 위쪽의 세로 본선을 확인한다.
    # 155746의 183프레임은 가로선 위에 x=193~205가 6줄 연속 남아 있다.
    xs=[]
    for row in rows[:11]:
        bands=[(a,b) for a,b in row if b-a+1>=15 and b>40 and a<280]
        if len(bands)!=1:
            break
        a,b=bands[0]
        x=(a+b)*.5
        if (not 22<=b-a+1<=60 or abs(x-160)>62 or
                (xs and (abs(xs[-1][0]-x)>6 or abs(xs[-1][1]-(b-a+1))>7))):
            break
        xs.append((x,b-a+1))
    if len(xs)>=5 and abs(xs[-1][0]-ref)<=32:
        return len(xs)-1,xs[-1][0],xs[-1][1]


def yellow_entry(an,ref):
    if (an.w==320 and an.h==240 and an.patch_fracs['yellow']>=.20
            and all(f<.06 for c,f in an.patch_fracs.items() if c!='yellow')):
        g=yellow_guide(an.raw_all,ref)
        if g and abs(g[1]-ref)<=16:
            return g[1]


def yellow_stop(home):
    f=max(p for p in (home/'survey-runs').glob('*-arrive/events.jsonl') if p.stat().st_size)
    p=read(f.parent/'arrive-plan.json')
    e=[json.loads(s) for s in f.read_text().splitlines()]
    end=e[-1]
    loc=end['explorer']['where']
    r=json.loads((f.parent/'steering.jsonl').read_text().splitlines()[-1])
    if (p['route']!=['N08','N06'] or p.get('resume') or p['tilt_ticks']!=758
            or e[0]['robot']!='physical-2' or end['reason']!='line_lost'
            or not loc['known'] or loc['last_node']!='N06' or loc['edge']!='E7'
            or end['explorer']['relocalized'] or r['patch']!='yellow' or r['split']
            or r['left'] or r['right'] or r['decision']['mode']!='through'
            or any(t.get('msg') in ('survey_approach','survey_extra_start') for t in e)
            or read(home/'visits-02.json')['visits'][-1]['goal']!='N08'):
        raise ValueError('check N06 entry stop')
    g=yellow_guide(r['raw_all'],r['decision']['previous'])
    if not g:
        raise ValueError('N06 upper stripe not confirmed')
    return f.parent.name,g[1],end['odo_mm']


def pink_config(cfg):
    # 2호기 758틱 실측. N07(153839) H 169~174, N03(151734) H 1~7.
    # E11/E12에서만 경계를 옮긴다. 출발 확인과 주행 중 같은 HSV를 쓴다.
    pc=cfg['patch']
    pc['colors']=dict(pc['colors'],pink=[[155,175]],red=[[0,6],[176,180]])


def pink_stop(home):
    f=max(p for p in (home/'survey-runs').glob('*-arrive/events.jsonl') if p.stat().st_size)
    p=read(f.parent/'arrive-plan.json')
    e=[json.loads(s) for s in f.read_text().splitlines()]
    tail=[json.loads(s) for s in (f.parent/'steering.jsonl').read_text().splitlines()[-3:]]
    if (p['route']!=['N02','N07'] or p['tilt_ticks']!=758 or p.get('pink_entry')
            or not p.get('survey') or e[0]['robot']!='physical-2'
            or e[-1]['reason']!='survey_track_or_route_unconfirmed'
            or not any(t.get('msg')=='nav_relocalized' and t.get('node')=='N03' for t in e)
            or read(home/'visits-02.json')['visits'][-1]['goal']!='N02'
            or len(tail)!=3 or tail[-1]['patch']!='red' or tail[-1]['left'] or tail[-1]['right']
            or any(t['lost_s'] or t['split'] for t in tail)):
        raise ValueError('check pink entry before resuming')
    return f.parent.name,tail[-2]['decision']['target'],p.get('spent_odo',0)+e[-1]['odo_mm']


def pink_entry(an,ref):
    if (an.w!=320 or an.h!=240 or an.ctrl_idx!=10 or an.patch_fracs['pink']<.20
            or any(v>=.06 for c,v in an.patch_fracs.items() if c!='pink')):
        return None
    xs=[]
    for row in an.raw_all[8:14]:
        bands=[(l,r) for l,r in row if r>=45 and r-l+1>=12]
        if len(bands)!=1:
            return None
        l,r=bands[0]
        x=(l+r)*.5
        if not 24<=r-l+1<=65 or abs(x-ref)>19 or abs(x-160)>55:
            return None
        xs.append(x)
    if max(xs)-min(xs)<15:
        return xs[2]


def blue_evidence(an, tracking=False):
    # E10 실제 N02 진입 65~67장: 파랑 / (파랑+하늘) 39~41%.
    # N08 진입은 20~24%. N03에서 직진한 구간 안에서만 혼합 인쇄색을 묶는다.
    f=an.patch_fracs
    blue=f.get('blue',0.)
    combined=blue+f.get('skyblue',0.)
    if any(a>=.06 for k,a in f.items() if k not in ('blue','skyblue')):
        return None
    if tracking:
        if combined>0 and blue>=.16*combined:
            f['skyblue'],f['blue']=0.,combined
        return None
    if combined<.28 or blue<.34*combined or an.w!=320 or an.h!=240:
        return None
    # N02 입구의 왼쪽 T가 9번째 줄까지 가려도 위아래 본선이 이어지는지 확인한다.
    if combined>=.45:
        g=yellow_guide(an.raw_all,160.)
        if (g and abs(g[1]-160)<=28 and all(len(row)==1
                and 28<=row[0][1]-row[0][0]+1<=67 and abs(sum(row[0])*.5-g[1])<=14
                for row in an.raw_all[-2:])):
            f['skyblue'],f['blue']=0.,combined
            return g[1]
    xs=[]
    for row in an.raw_all[9:14]:
        if len(row)!=1 or not 28<=row[0][1]-row[0][0]+1<=67:
            return None
        x=sum(row[0])*.5
        if abs(x-160)>30:
            return None
        xs.append(x)
    if max(xs)-min(xs)>14:
        return None
    f['skyblue'],f['blue']=0.,combined
    return xs[1]


def blue_stop(home):
    f=max(p for p in (home/'survey-runs').glob('*-arrive/events.jsonl') if p.stat().st_size)
    e=[json.loads(s) for s in f.read_text(encoding='utf-8').splitlines()]
    p=read(f.parent/'arrive-plan.json')
    tail=[json.loads(s) for s in (f.parent/'steering.jsonl').read_text().splitlines()[-3:]]
    # 160225처럼 합류 처리 중 기본 정차만 끝난 경우. 이미 추가 주행한 기록은 제외한다.
    end=e[-1]
    state=end.get('explorer') or {}
    loc=state.get('where') or {}
    if (p.get('survey') and not p.get('resume') and p['route']==['N03','N02']
            and p['tilt_ticks']==758 and e[0]['robot']=='physical-2'
            and end.get('reason')=='nav_arrived' and state.get('final')=='N02'
            and state.get('relocalized')==0 and loc.get('known') and loc.get('edge')=='E11'
            and loc.get('last_node')=='N02' and loc.get('next_node')=='N07'
            and any(t.get('type')=='patch' and t.get('color')=='blue' for t in e)
            and not any(t['type']=='gap' or t.get('msg') in ('survey_approach','survey_extra_start') for t in e)
            and read(home/'visits-02.json')['visits'][-1]['goal']=='N03'
            and len(tail)==3 and all(r['patch']=='blue' and not r['split'] and not r['lost_s'] for r in tail)
            and tail[-1]['left']==tail[-1]['right']==0 and abs(tail[-2]['decision']['target']-160)<22):
        return f.parent.name,end['odo_mm']
    if (p.get('resume') or p['route']!=['N03','N02'] or p['tilt_ticks']!=758
            or e[0]['robot']!='physical-2' or not any(t.get('node')=='N08' and
            t.get('msg')=='nav_relocalized' for t in e) or e[-1]['reason']!='survey_track_or_route_unconfirmed'
            or read(home/'visits-02.json')['visits'][-1]['goal']!='N03'
            or len(tail)!=3 or any(t['split'] or t['lost_s'] or not t.get('decision')
               or abs(t['decision']['target']-160)>20 for t in tail)):
        raise ValueError('check N02 entry before approaching')
    return f.parent.name,e[-1]['odo_mm']


def confirm_patch(dest):
    # Jupyter 터미널에서 잘못 인코딩된 한글 조합 바이트가 들어올 수 있다.
    # 유효한 영문 번호만 확인 처리한다. 잘못된 입력은 다음 구간을 시작하지 않는다.
    while True:
        print('패치 위 '+dest+' / 중앙 '+dest+' CENTER / 종료 Enter > ',end='',flush=True)
        raw=sys.stdin.buffer.readline()
        if not raw:
            return ''
        raw=raw.strip()
        if raw.startswith(b'\x1b[200~') and raw.endswith(b'\x1b[201~'):
            raw=raw[6:-6].strip()
        if not raw:
            return ''
        if raw.upper() in (dest.encode('ascii'),(dest+' CENTER').encode('ascii')):
            return raw.upper().decode('ascii')
        print('정지 상태입니다. 영문으로 '+dest+'만 입력하거나 Enter로 종료하세요.',flush=True)


def tour(home, launcher, args):
    config = read(home/'patches02.json')
    ring = config['mainline']
    colors = config['patches']
    route_map = read(home/'full-map02.json')
    inner=args[0] if len(args)==1 and args[0] in ('E13','E14') else None
    if inner:
        key={'E13':'N01>J02>N03','E14':'N06>J06>N04'}[inner]
        shortcut=route_map['routes'][key]
        route=shortcut['path']
        if (len(route)!=4 or shortcut['edges'][1]!=inner or shortcut['turns']!={route[1]:'right'}
                or (route_map['edges'][inner]['start'],route_map['edges'][inner]['end'])!=tuple(route[1:3])):
            raise SystemExit('check inner map direction')
        args=[route[0]]
    from_yellow=args[:1]==['N06+']
    if from_yellow:
        args=['N08']+args[1:]
    from_pink=args[:1]==['N07+']
    if from_pink:
        args=['N02']+args[1:]
    from_e11=args[:1]==['E11']
    if from_e11:
        if args!=['E11','N07']:
            raise SystemExit('E11 resume ends at N07')
        args=['N02','N07']
    from_blue=args[:1]==['N02+']
    if from_blue:
        args=['N03']+args[1:]
    enter_red=args[:1]==['N03+']
    if enter_red:
        args=['N03']+args[1:]
    from_e6=args[:1]==['E6']
    fork=args[0] if args and args[0] in ('J06','J02') else None
    if fork:
        args=[{'J06':'N06','J02':'N01'}[fork]]+args[1:]
    if from_e6:
        args=['N08']+args[1:]
    if len(args) not in (1,2) or any(n not in colors for n in args) or not sys.stdin.isatty():
        raise SystemExit('survey02.py START [LAST]   (forward direction)')
    start = args[0]
    chain = ring[ring.index(start):]+ring[:ring.index(start)]+[start]
    if len(args)==2:
        chain=chain[:chain.index(args[1],1)+1]
    if inner:
        chain=route
        print('INNER',inner,'right at',route[1],'to',route[2],'only',flush=True)
    book = home/'visits-02.json'
    visits = read(book) if book.is_file() else dict(robot='physical-2',map=route_map['map_sha256'],visits=[])
    if visits['robot']!='physical-2' or visits['map']!=route_map['map_sha256']:
        raise SystemExit('Check vehicle and map version')
    print('Forward, one leg per ARRIVE:', ' -> '.join(chain),flush=True)
    log_dir = home/'survey-runs'
    log_dir.mkdir(exist_ok=True)
    if enter_red:
        # 첫 프레임에 구동 없이 거절된 N03 접근은 마지막 도착 이력을 대체하지 않는다.
        for prev in sorted(log_dir.glob('*-arrive/events.jsonl'),reverse=True):
            if not prev.stat().st_size:
                continue
            current=read(prev.parent/'arrive-plan.json')
            if current.get('near_stop')=='N03':
                lines=(prev.parent/'steering.jsonl').read_text().splitlines()
                if len(lines)==1:
                    row=json.loads(lines[0])
                    if row['frame']==0 and row['left']==row['right']==0 and row['patch']=='red':
                        continue
            break
        prior=[json.loads(s) for s in prev.read_text(encoding='utf-8').splitlines()]
        where=prior[-1]['explorer']['where']
        if (prior[-1]['reason']!='nav_arrived' or where.get('last_node')!='N03'
                or where['next_node']!='N02' or not where['known']
                or not any(e.get('color')=='red' for e in prior)
                or read(prev.parent/'arrive-plan.json')['route']!=['N06','J06','J07','N03']):
            raise ValueError('not at N03 entry')
        old=set(log_dir.iterdir())
        rc=subprocess.call([sys.executable,'-B',str(launcher),'arrive','N02','--start','N03',
                            '--via','N02','--visit','--near-stop'],cwd=str(home))
        new=[d for d in set(log_dir.iterdir())-old if (d/'events.jsonl').is_file()]
        if rc not in (0,1) or len(new)!=1:
            return 1
        events=[json.loads(s) for s in (new[0]/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        end=events[-1]
        if (end.get('reason')!='N03_red_clear' or end.get('type')!='end'
                or any(e['type']=='gap' for e in events) or end['explorer']['relocalized']!=0):
            return 1
        print('STOPPED N03',new[0].name,flush=True)
        answer=confirm_patch('N03')
        if answer not in ('N03','N03 CENTER'):
            return 1
        visits['visits'].append(dict(run=new[0].name,route=['N06','J06','J07','N03'],goal='N03',
                  color='red',center=answer.endswith(' CENTER'),continuous=False,
                  extra_s=next((t['elapsed_s'] for t in events if t.get('msg')=='survey_extra_end'),0.),
                  physical_confirmation='center' if answer.endswith(' CENTER') else 'on_patch',
                  map_mm=route_map['routes']['N06>J06>N03']['map_mm'],camera_ticks=758,
                  resume_from=prev.parent.name,odo_mm=end['odo_mm'],
                  elapsed_s=round(end['ts']-events[0]['ts'],3),observed_at=time.time()))
        save(book,visits)
        print('SAVED N03',flush=True)
    i = 0
    for k,dest in enumerate(chain[1:],1):
        if dest not in colors:
            continue
        path = chain[i:k+1]
        i = k
        key = '>'.join([path[0], path[1], dest])
        link = route_map['routes'][key]
        if link['path']!=path:
            raise SystemExit('Map and outer ring disagree: '+key)
        print('NEXT',path[0],'->',dest,colors[dest][1],link['map_mm'],'mm on map', flush=True)
        old = set(log_dir.iterdir())
        cmd = [sys.executable,'-B',str(launcher),'arrive',dest,'--start',path[0],'--via',path[1],'--visit']
        if from_blue and path==['N03','N02']:
            cmd+=['--resume-blue']
        if from_e6 and path==['N08','N06']:
            cmd += ['--resume-e6']
        if from_e11:
            cmd += ['--resume-e11']
        if from_pink and path==['N02','N07']:
            cmd += ['--resume-pink']
        if from_yellow and path==['N08','N06']:
            cmd += ['--resume-yellow']
        if fork and path[1]==fork:
            cmd += ['--resume-fork']
        if path == ['N01','J02','J03','N04']:
            cmd += ['--j02-memory']
        # 한 구간을 끝낸 프로세스가 모터를 정지하고 종료한 뒤에만 결과를 읽는다.
        rc = subprocess.call(cmd,cwd=str(home))
        fresh = [p for p in set(log_dir.iterdir())-old if p.name.endswith('-arrive')]
        if rc != 0 or len(fresh)!=1:
            print('STOP: no next leg. Check last stop and actual location.',flush=True)
            return 1
        run = fresh[0]
        plan = read(run/'arrive-plan.json')
        events = [json.loads(s) for s in (run/'events.jsonl').read_text(encoding='utf-8').splitlines()]
        end = events[-1]
        state = end.get('explorer') or {}
        if inner:
            choices=[t for t in events if t.get('type')=='split']
            if (len(choices)!=1 or choices[0].get('choice')!='right'
                    or not any(t.get('msg')=='nav_choice' and t.get('choice')=='right'
                            and any(i[-1]==path[1] for i in t.get('interps',[])) for t in events)
                    or (state.get('where') or {}).get('last_node')!=dest):
                print('STOP: inner branch not verified',run.name,flush=True)
                return 1
        seen = [e for e in events if e['type']=='patch' and e.get('color')==colors[dest][1]]
        if plan.get('e14_once'):
            tail=[e for e in events if e.get('msg') in
                  ('E14_N04_reference','survey_extra_start','survey_extra_end')]
            if (inner!='E14' or [e['msg'] for e in tail]!=
                    ['E14_N04_reference','survey_extra_start','survey_extra_end']
                    or tail[0].get('source')!=E14_TAIL or tail[1].get('seconds')!=1.50):
                print('STOP: E14 extension not verified',run.name,flush=True)
                return 1
        if (not seen or plan.get('route')!=path or not plan.get('survey')
                or events[0].get('robot')!='physical-2' or end.get('reason')!='nav_arrived'
                or state.get('final')!=dest or state.get('relocalized')!=0
                or any(e['type']=='gap' for e in events)):
            print('STOP: arrival not verified',run.name,flush=True)
            return 1
        print('STOPPED',dest,run.name,flush=True)
        print('정차 확인 중입니다. 여기에 실행 명령을 붙여넣지 마세요.',flush=True)
        answer=confirm_patch(dest)
        if not answer:
            print('Not confirmed. No next leg.')
            return 1
        record = dict(run=run.name,route=path,goal=dest,color=colors[dest][1],
                      inner_edge=inner,
                      extra_s=next((t['elapsed_s'] for t in events if t.get('msg')=='survey_extra_end'),0.),
                      physical_confirmation='center' if answer.endswith(' CENTER') else 'on_patch',
                      continuous=not plan.get('resume',False),resume_from=plan.get('resume_from'),
                      center=answer.endswith(' CENTER'),map_mm=link['map_mm'],
                      camera_ticks=plan['tilt_ticks'],odo_mm=end['odo_mm'],
                      elapsed_s=round(end['ts']-events[0]['ts'],3),
                      first_seen_s=round(seen[0]['ts']-events[0]['ts'],3),
                      observed_at=time.time())
        visits['visits'].append(record)
        save(book,visits)
        print('SAVED', dest, 'visited:', sorted(set(v['goal'] for v in visits['visits'])),flush=True)
    print('Requested legs complete. Motors stopped.')
    return 0


if __name__=='__main__':
    home = Path(__file__).resolve().parent
    with (home/'survey.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            sys.exit(tour(home,home/'survey_start02.py',sys.argv[1:]))
        except (EOFError,KeyboardInterrupt):
            sys.exit('STOP: interrupted')
