"""Send only measured motions and independently confirmed stops to the local observer."""
import json
import math
import os
import time
from .probe import ROOT, STATE
from .trial_log import observations, read_evidence


_LIMITS = {'outbound': 370., 'turn': 180., 'return': 965.}
_RETURN_NODES = ('N02', 'N03', 'J07', 'J06', 'N06')


def _return_segments():
    """Locate estimated x on warehouse_01, not the physical junction odometer.

    The display draws J07 and J06 at different offsets from their surveyed
    positions. Changing edges at a physical junction would jump on screen.
    """
    from server.map_tracking import DisplayMap
    layout = DisplayMap()
    start = layout.xy['N03'][0] - .165
    segments = []
    for a, b in zip(_RETURN_NODES, _RETURN_NODES[1:]):
        p, q = layout.xy[a], layout.xy[b]
        if layout.lines.get((a, b)) != [p, q] or p[1] != q[1] or p[0] >= q[0]:
            raise ValueError('unexpected return display edge')
        segments.append((a, b, round((p[0]-start)*1000, 6), round((q[0]-start)*1000, 6)))
    if segments[0][2:] != (-185., 165.) or segments[-1][3] != _LIMITS['return']:
        raise ValueError('unexpected return display span')
    return segments


def _frame_prefix(mode):
    if mode not in _LIMITS:
        raise ValueError('unknown display mode')
    return 'AGV_FRAME ' if mode == 'outbound' else 'AGV_FRAME ' + mode + ' '


def save(folder,kind,stamp,**values):
    doc=dict(kind=kind,captured_at=stamp,robot_id='physical-2',trial_id=folder.name,**values)
    dest=STATE/'display.json'
    tmp=dest.with_suffix('.%s.tmp'%os.getpid())
    tmp.write_text(json.dumps(doc),encoding='ascii')
    for attempt in range(5):
        try:
            os.replace(tmp,dest)
            return
        except PermissionError:
            if attempt==4:
                raise
            time.sleep(.01)


def confirmed(folder,yaw=None):
    path=folder/'arrival.json'
    data=read_evidence(path)
    events=observations(data,time.time())
    if (data['trial_id']!=folder.name or events[-1]['event_type']!='ARRIVAL'
            or max((STATE/'trials').iterdir(),key=lambda f:f.stat().st_ctime_ns)!=folder
            or yaw not in (0,180,None)):
        raise ValueError('최신 현장 정차 확인이 필요합니다.')
    save(folder,'confirmed_stop',path.stat().st_mtime,node=data['target'],yaw=yaw)


class CameraFeed:
    """Independent trial feeds. Turn samples are observed yaw in degrees.

    Return distance is cumulative eastward travel, starting 165 mm west
    of N03. Neither mode supplies a confirmed stop or a node observation.
    """
    def __init__(self,folder,mode='outbound'):
        self.folder=folder
        self.mode=mode
        self.prefix=_frame_prefix(mode)
        self.segments=_return_segments() if mode!='outbound' else ()
        self.previous=None
        self.last=-1.
        self.offset=None

    def _position(self,value):
        if self.mode=='outbound':
            return dict(edge=['N03','N02'],fraction=min(value/350.,.995))
        distance=0. if self.mode=='turn' else value
        for a,b,start,end in self.segments:
            if start<=distance<end or distance==end==_LIMITS['return']:
                pose=dict(edge=[a,b],fraction=(distance-start)/(end-start))
                if self.mode=='turn':
                    pose['yaw']=value
                return pose
        raise ValueError('outside return display')

    def receive(self,line):
        try:
            if not isinstance(line,str) or not line.startswith(self.prefix):
                return
            stamp,value=map(float,line[len(self.prefix):].split())
            now=time.time()
            if not (0<stamp<1e10 and math.isfinite(value)
                    and 0<=value<=_LIMITS[self.mode] and stamp>self.last):
                return
            if self.previous is not None:
                if ((self.mode=='turn' and value>self.previous)
                        or (self.mode=='return' and value<self.previous)):
                    return
            # The separate serial reader reports the same Jetson monotonic clock.
            # Do not replay a buffered drive after an SSH outage.
            sensor=json.loads((ROOT/'.venv'/'esp32-02.json').read_bytes())
            t=sensor['timestamp']
            if not 0<=now-t<1.0:
                return
            sent=sensor['raw']['sent']
            if type(sent) not in (int,float) or not 0<sent<1e10:
                return
            sample=t-sent
            self.offset=sample if self.offset is None else min(self.offset,sample)
            captured=stamp+self.offset
            if not -.23<=now-captured<.75:
                return
            save(self.folder,'frame',min(captured,now),**self._position(value))
            self.last,self.previous=stamp,value
            with (self.folder/'frames.jsonl').open('a',encoding='ascii') as f:
                row=[stamp,value,now,captured]
                if self.mode!='outbound':
                    row.append(self.mode)
                print(json.dumps(row),file=f)
        except (ValueError,TypeError,OSError,KeyError,OverflowError):
            return


def remote_frames(mode='outbound'):
    # Low-rate nonblocking output. No waiting for the SSH client in the motor loop.
    prefix=_frame_prefix(mode)
    parameter={'outbound':'travel_mm','turn':'observed_yaw_deg','return':'traveled_mm'}[mode]
    return """
_last_frame_time=0.
def trial_frame({parameter}):
    global _last_frame_time
    import select,os,time
    value={parameter}
    if isinstance(value,bool) or not isinstance(value,(float,int)) or not 0<=value<={limit}:
        return
    now=time.monotonic()
    if now-_last_frame_time<.10:
        return
    _last_frame_time=now
    try:
        if select.select([], [1], [], 0)[1]:
            os.write(1,('{prefix}%.5f %.2f\\n' % (now,value)).encode('ascii'))
    except OSError:
        pass
""".format(prefix=prefix,parameter=parameter,limit=_LIMITS[mode])
