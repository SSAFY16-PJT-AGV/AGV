"""PC-local, display-only projection of supervised physical-2 camera trials."""
import json
import math
from pathlib import Path
import re
import time


FILE = Path(__file__).resolve().parents[1]/'.field'/'02'/'display.json'


def overlay(snapshot, layout, path=FILE, now=None):
    """A historical stop never refreshes live pose age or feeds LiveRisk."""
    if (snapshot.get('state') not in ('stale','waiting') or snapshot.get('robots')
            or snapshot.get('map_id')!='warehouse_01' or snapshot.get('patch_readers')):
        return snapshot
    now=time.time() if now is None else now
    try:
        if path.is_symlink() or path.stat().st_size>2048:
            return snapshot
        d=json.loads(path.read_bytes())
        stamp=d['captured_at']
        if (d['robot_id']!='physical-2' or not re.fullmatch('[a-f0-9]{32}',d['trial_id'])
                or type(stamp) not in (float,int) or not 0<=now-stamp<7200):
            return snapshot
        base=dict(agv_id='AGV_02',robot_id='physical-2',captured_at=stamp)
        if d['kind']=='confirmed_stop':
            node=d['node']
            if node not in ('N02','N03','N06') or d['yaw'] not in (0,180,None):
                return snapshot
            x,y=layout.xy[node]
            stop=dict(base,source='confirmed_stop',current_node=node,x=x,y=y,yaw=d['yaw'])
            return dict(snapshot,state='stopped',last_stop=stop)
        if d['kind']!='frame' or now-stamp>=1.2:
            return snapshot
        a,b=d['edge']
        if (a,b) not in (('N03','N02'),('N02','N03'),('N03','J07'),('J07','J06'),('J06','N06')):
            return snapshot
        frac=d['fraction']
        if type(frac) not in (float,int) or not math.isfinite(frac) or not 0<=frac<=1:
            return snapshot
        p=layout.project(dict(status='MOVING',map_id='mat_ssafy_v3@v0',
                         last_node=a,next_node=b,edge=[a,b],progress=frac))
        if p:
            p.update(base,source='trial_estimate',vehicle_status='trial_estimate')
            return dict(snapshot,state='live',robots=[p])
    except (KeyError,TypeError,ValueError,OSError,RecursionError):
        pass
    return snapshot
