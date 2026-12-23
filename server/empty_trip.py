"""Single-session no-cargo trip. HTTP loopback and read-only Unreal editor feed."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import threading
import time

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
import paho.mqtt.client as mqtt
from server.field_milk import one_lap, MAP

COMMAND = '공급 선반에서 우유 가지고 우유 선반에 둬'
STEPS = ('READY','D07','GREEN','SUPPLY','PASS','CROSS','RED','BLUE','DONE')
MARKS = ('orange','yellow','red','blue')
# Only report the most recent checkpoint, never extrapolate with elapsed time.
NODES = ('D07','D07','N07','N01','N01',None,'N03','N02','N02')
RAW = json.loads((Path(__file__).parent/'examples/mat_ssafy_v3.json').read_bytes())
XY = {n['id']:(n['x'],n['y']) for n in RAW['nodes']}


class Mission:
    robot_index = 0
    command = COMMAND

    def __init__(self,session, *, defer_route=False):
        self.session = session
        self.order = None if defer_route else one_lap(session)
        self.sent = False
        self.phase = 'WAIT'
        self.last_seq = 0
        self.received = None
        self.reason = ''
        self.last = None

    def start(self,text,now):
        if (self.sent or self.phase!='READY' or now-self.received>.6
                or self.order is None or ' '.join(text.split())!=self.command):
            raise ValueError('requires exact command and fresh idle AGV')
        self.sent=True
        return self.order

    def accept(self,msg,now):
        seq,phase=msg['seq'],msg['phase']
        if (msg['session']!=self.session or type(seq)!=int or seq<=self.last_seq
                or type(msg['zero'])!=bool or self.phase in ('STOP','FAILED')):
            raise ValueError('unexpected session or sequence')
        if phase=='FAILED':
            self.reason=str(msg.get('reason','AGV stopped'))[:180]
        else:
            i=STEPS.index(phase)
            prev=-1 if self.phase=='WAIT' else STEPS.index(self.phase)
            if i not in (prev,prev+1) or (i and not self.sent):
                raise ValueError('invalid progress')
            if msg['seen']!=list(MARKS[:(0,0,0,1,1,2,3,4,4)[i]]):
                raise ValueError('landmark mismatch')
            if phase in ('READY','SUPPLY','BLUE','DONE') and not msg['zero']:
                raise ValueError('missing stop')
        self.phase,self.last_seq,self.received,self.last=phase,seq,now,msg

    def frame(self,now, *, fixed_route=True):
        age=None if self.received is None else max(0.,now-self.received)
        def blank(k):
            return dict(id='AGV_0'+str(k),link='OFFLINE',status=None,node=None,position=None,
                        battery=None,age=None,risk=None,plan=[],held=None,waiting_for=None,reason=None)
        robots = [blank(1), blank(2)]
        row = robots[self.robot_index]
        if age is not None:
            row.update(age=age,link='STALE')
            if age<=.8:
                row.update(link='ONLINE',status=self.phase)
                if fixed_route and self.phase in STEPS:
                    i=STEPS.index(self.phase)
                    node=NODES[i]
                    route=self.order['nodes']
                    if node is not None:
                        x,y=XY[node]
                        if self.sent:
                            row['plan']=route[route.index(node)+1:]
                    else:
                        # Yellow lies between the two central junctions in this half mat.
                        x,y=[(u+v)/2 for u,v in zip(XY['J02'],XY['J07'])]
                        row['plan']=['J07','N03','N02']
                    row.update(node=node,position=dict(x=x,y=y,yaw=None))
        return dict(type='editor.v1',mode='PHYSICAL',map_id=MAP,sent_at=time.time(),
                    robots=robots)


class Service:
    def __init__(self,folder,session, *, mission=None):
        self.folder=Path(folder)
        self.order_folder=self.folder
        self.m=mission if mission is not None else Mission(session)
        self.base='transit/'+session+'/'
        self.lock=threading.RLock()
        self.link=False
        self.watchers={}
        self.started=None
        self.client=None
        self.running=True

    def watching(self,now):
        return any(0<=now-t<.6 for t in self.watchers.values())

    def status_snapshot(self):
        """Use one instant for motion authority, display age and the last observation."""
        with self.lock:
            now = time.monotonic()
            packet = self.m.frame(now)
            robot = packet['robots'][self.m.robot_index]
            captured = None if robot['age'] is None else packet['sent_at'] - robot['age']
            return dict(phase=self.m.phase, reason=self.m.reason, sent=self.m.sent, broker=self.link,
                        editor=self.watching(now), last=self.m.last, robot=robot, captured_at=captured,
                        **{k: packet[k] for k in ('route_check','replan','last_confirmed') if k in packet})

    def stop(self,reason):
        with self.lock:
            if self.m.phase in ('DONE','STOP','FAILED'):
                return
            self.m.phase,self.m.reason='STOP',reason
            if self.link:
                self.client.publish(self.base+'stop',self.m.session,qos=1,retain=False)

    def connect(self,host,port):
        cl=self.client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id='pc-'+self.m.session,
                                   reconnect_on_failure=False)
        cl.tls_set(*(str(self.folder/n) for n in ('ca.crt','server.crt','server.key')))
        cl.will_set(self.base+'stop',self.m.session,qos=1,retain=False)
        def connected(c,u,f,code,props):
            if code==0:
                c.subscribe(self.base+'progress',1)
        def subscribed(c,u,mid,codes,props):
            self.link=(len(codes)==1 and codes[0]==1)
        def disconnected(*a):
            self.link=False
            self.stop('broker disconnected')
        def message(c,u,msg):
            if msg.retain or msg.topic!=self.base+'progress':
                return
            with self.lock:
                try:
                    obj=json.loads(msg.payload)
                    if obj==self.m.last and msg.dup:
                        return
                    self.m.accept(obj,time.monotonic())
                    with (self.folder/'progress.jsonl').open('a',encoding='utf8') as f:
                        f.write(json.dumps(obj)+'\n')
                except (KeyError,TypeError,ValueError,OSError):
                    self.stop('invalid telemetry')
        cl.on_connect,cl.on_subscribe=connected,subscribed
        cl.on_disconnect,cl.on_message=disconnected,message
        cl.connect(host,port,keepalive=6)
        cl.loop_start()
        threading.Thread(target=self.monitor,daemon=True).start()

    def monitor(self):
        while self.running:
            with self.lock:
                now=time.monotonic()
                if self.m.sent and self.m.phase not in ('FAILED','STOP','DONE'):
                    if (not self.link or not self.watching(now) or now-self.m.received>.8
                            or now-self.started>210 or (self.folder/'STOP').exists()):
                        self.stop('operator stop, watchdog or loss of editor')
                    else:
                        self.client.publish(self.base+'permit',str(self.m.last_seq),qos=0,retain=False)
            time.sleep(.1)

    def operator_stop(self):
        self.stop('operator')

    def submit(self,text):
        with self.lock:
            now=time.monotonic()
            if not self.link or not self.watching(now) or (self.folder/'STOP').exists():
                raise ValueError('editor or transport unavailable')
            order=self.m.start(text,now)
            payload=json.dumps(order,separators=(',',':'))
            self.started=now
            with (self.order_folder/'submitted.json').open('x',encoding='utf8') as f:
                f.write(payload)
            if self.client.publish(self.base+'order',payload,qos=1,retain=False).rc!=0:
                self.stop('publish uncertain')
                raise ValueError('publish uncertain')
            return order


def make_app(svc,port):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    @app.get('/status')
    def state():
        return svc.status_snapshot()

    @app.post('/command')
    async def submit(request:Request):
        if (request.headers.get('host')!='127.0.0.1:'+str(port) or request.headers.get('origin')
                or request.headers.get('content-type')!='application/json'):
            raise HTTPException(403)
        try:
            data=await request.json()
            if not isinstance(data,dict) or set(data)!= {'command'} or not isinstance(data['command'],str):
                raise ValueError('invalid request')
            if data['command']=='정지':
                svc.operator_stop()
                return {'phase':svc.m.phase}
            if not secrets.compare_digest(request.headers.get('x-transit-key',''),
                                          (svc.folder/'local.key').read_text('ascii').strip()):
                raise HTTPException(403)
            return svc.submit(data['command'])
        except (ValueError,OSError) as exc:
            raise HTTPException(409,str(exc)) from exc

    @app.websocket('/ws/digital-twin')
    async def feed(ws:WebSocket):
        if (ws.headers.get('origin') or ws.query_params.get('view')!='editor-v1'
                or not secrets.compare_digest(ws.headers.get('authorization',''),
                                              'Bearer '+os.environ['AGV_OBSERVATION_API_TOKEN'])):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            while True:
                with svc.lock:
                    packet=svc.m.frame(time.monotonic())
                await asyncio.wait_for(ws.send_json(packet),.4)
                with svc.lock:
                    svc.watchers[ws]=time.monotonic()
                try:
                    event=await asyncio.wait_for(ws.receive(),.10)
                    if event['type']!='websocket.disconnect':
                        await ws.close(code=1008)
                    return
                except asyncio.TimeoutError:
                    pass
        except (WebSocketDisconnect,OSError):
            pass
        finally:
            with svc.lock:
                svc.watchers.pop(ws,None)
    return app


def main(service_type=Service):
    import uvicorn
    p=argparse.ArgumentParser()
    p.add_argument('--folder',type=Path,required=True)
    args=p.parse_args()
    cfg=json.loads((args.folder/'session.json').read_text('utf8'))
    if not os.environ.get('AGV_OBSERVATION_API_TOKEN') or (args.folder/'submitted.json').exists():
        p.error('fresh server session required')
    svc=service_type(args.folder,cfg['session'])
    with (args.folder/'local.key').open('x',encoding='ascii') as token:
        token.write(secrets.token_hex(32))
    try:
        svc.connect(cfg['host'],cfg['port'])
        uvicorn.run(make_app(svc,cfg['editor_port']),host='127.0.0.1',port=cfg['editor_port'],proxy_headers=False)
    finally:
        svc.running=False
        svc.stop('server shutdown')
        if svc.client:
            svc.client.disconnect()
            svc.client.loop_stop()


if __name__=='__main__':
    main()
