"""Run one physical-1 replenishment via a dedicated, non-persistent mTLS broker."""
import argparse
import hashlib
import json
from pathlib import Path
import queue
import re
import time

import paho.mqtt.client as mqtt
from agv.link.orders import OrderBook
from server.field_robot_contract import validate_field_robot_order
from server.field_map_planner import plan_field_route
from server.physical_task_inbox import MAP

ROBOT = 'physical-1'
BASE = 'agv/'+ROBOT+'/'
CHECK = 'check/'+ROBOT+'/'


def one_lap(session):
    """Physical mat without shelves. Two stops with one immutable order."""
    if not re.fullmatch('[a-f0-9]{16}',session):
        raise ValueError('bad session')
    raw = json.loads((Path(__file__).parent/'examples/mat_ssafy_v3.json').read_bytes())
    nodes = ['D07','N07','N01','J02','J07','N03','N02']
    edges = {(e['from'],e['to']) for e in raw['edges']}
    if raw['map_id']+'@v'+str(raw['version'])!=MAP or any(
            (a,b) not in edges and (b,a) not in edges for a,b in zip(nodes,nodes[1:])):
        raise ValueError('missing field edge')
    order = dict(order_id=session+'-transit', seq=1, map_id=MAP, nodes=nodes,
                 released_until='N02', action_at_end=dict(type='none'))
    validate_field_robot_order(order)
    OrderBook(MAP).check(order)
    return order


def plan(session,inspect_supply=False,operation='observe',supply_mode=None):
    if not re.fullmatch('[a-f0-9]{16}', session):
        raise ValueError('bad session')
    raw = json.loads((Path(__file__).parent/'examples/mat_ssafy_v3.json').read_bytes())
    if supply_mode=='to-milk' and not inspect_supply:
        route=plan_field_route(raw,map_ref=MAP,incoming_edge='E_D01',goal='N02')
        if list(route.nodes)!=['D01','N01','N07','N02']:
            raise ValueError('unverified field route')
        order=dict(order_id=session+'-to-milk',seq=1,map_id=MAP,nodes=list(route.nodes[1:]),
                   released_until='N02',action_at_end=dict(type='none'))
        validate_field_robot_order(order)
        OrderBook(MAP).check(order)
        return [order]
    if supply_mode is not None:
        if inspect_supply or supply_mode not in ('backoff','load'):
            raise ValueError('unsupported N01 load mode')
        route=plan_field_route(raw,map_ref=MAP,incoming_edge='E12',goal='D01')
        order=dict(order_id=session+'-'+supply_mode,seq=1,map_id=MAP,nodes=list(route.nodes),
                   released_until='D01',action_at_end=dict(type='load',shelf='N01',slot=1,slot_id=1,item='milk'))
        validate_field_robot_order(order)
        OrderBook(MAP).check(order)
        return [order]
    if inspect_supply:
        if operation not in ('observe','scan','hold','resume-scan','aim'):
            raise ValueError('unknown observation mode')
        route=plan_field_route(raw,map_ref=MAP,incoming_edge='E12',goal='D01')
        order=dict(order_id=session+'-'+operation,seq=1,map_id=MAP,nodes=list(route.nodes),
                   released_until='D01',action_at_end=dict(type='observe',shelf='N01'))
        validate_field_robot_order(order)
        OrderBook(MAP).check(order)
        return [order]
    orders = []
    for op, edge, goal, shelf, sid in [('load','E_D07','D01','N01',1),
                                      ('unload','E_D01','D02','N02',5)]:
        route = plan_field_route(raw,map_ref=MAP,incoming_edge=edge,goal=goal)
        order = dict(order_id=session+'-'+op,seq=1,map_id=MAP,nodes=list(route.nodes),
                     released_until=goal,action_at_end=dict(type=op,shelf=shelf,slot_id=sid,slot=1,item='milk'))
        validate_field_robot_order(order)
        OrderBook(MAP).check(order)
        orders.append(order)
    return orders


def confirmed(order, state, result, views):
    try:
        return _confirmed(order,state,result,views)
    except (KeyError,IndexError,TypeError,AttributeError):
        return False


def _confirmed(order,state,result,views):
    action = order['action_at_end']
    if action['type'] not in ('load','unload'):
        return False
    load = action['type']=='load'
    cargo = 'milk' if load else None
    if (not state.get('robot_session') or state['status']!='IDLE' or state['carrying']!=cargo or
            state.get('task') or state['seq']!=order['seq'] or
            state['released_until']!=order['released_until'] or
            state['last_node']!=order['released_until'] or state.get('error') or state.get('rejected') or
            result['type']!='task_result' or result['result']!='done' or result['carrying']!=cargo or
            result['action']!=action['type'] or result['item']!='milk' or result['slot_id']!=action['slot_id'] or
            result['shelf']!=action['shelf'] or result['slot']!=1):
        return False
    for msg in (state,result,views['before'],views['after']):
        if (msg['order_id']!=order['order_id'] or msg['map_id']!=MAP or
                msg['robot_session']!=state['robot_session']):
            return False
    for which, occupied in [('before',load),('after',not load)]:
        view = views[which]
        slot = view['slots'][0]
        if (view['type']!='shelf_state' or view['seen'] is not True or view['wrong_shelf'] is not None or
                view['shelf']!=action['shelf'] or view['phase']!=which or
                slot['slot']!=1 or slot['slot_id']!=action['slot_id'] or
                slot['item']!=('milk' if occupied else 'empty') or
                slot['state']!=('occupied' if occupied else 'empty') or
                slot.get('product_type')!=('milk' if occupied else None) or
                slot.get('marker_id')!=(30 if occupied else None)):
            return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('host')
    ap.add_argument('port',type=int)
    ap.add_argument('tls',type=Path)
    ap.add_argument('out',type=Path)
    mode=ap.add_mutually_exclusive_group()
    mode.add_argument('--inspect-supply',action='store_true')
    mode.add_argument('--supply-mode',choices=['backoff','load','to-milk'])
    ap.add_argument('--camera-action',choices=['observe','scan','hold','resume-scan','aim'])
    a = ap.parse_args()
    if a.camera_action and not a.inspect_supply:
        ap.error('--camera-action requires --inspect-supply')
    a.out.mkdir(exist_ok=False,parents=True)
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,clean_session=True,reconnect_on_failure=False)
    c.tls_set(*[str(a.tls/k) for k in ('ca.crt','server.crt','server.key')])
    inbox = queue.Queue(512)
    topics = [CHECK+k for k in ('ready','photo','after','accepted','loaded','result')]
    topics += [BASE+k for k in ('task','shelf','state','event')]
    def message(client,u,m):
        if not m.retain and (m.qos==1 or m.topic==BASE+'state') and not inbox.full():
            inbox.put_nowait((m.topic,bytes(m.payload),time.monotonic()))
    def send(order):
        payload=json.dumps(order,separators=(',',':')).encode()
        with (a.out/(order['action_at_end']['type']+'.json')).open('xb') as f:
            f.write(payload)
        info=c.publish(BASE+'order',payload,qos=1,retain=False)
        info.wait_for_publish(timeout=2)
        if not info.is_published():
            raise RuntimeError('unknown delivery')
        print('PUBLISHED',order['order_id'],flush=True)
        return hashlib.sha256(payload).hexdigest()
    c.on_connect=lambda client,u,f,rc,p: client.subscribe([(k,1) for k in topics]) if rc==0 else None
    c.on_subscribe=lambda *args: print('LISTENING',flush=True)
    c.on_message=message
    c.connect(a.host,a.port,10)
    c.loop_start()
    try:
        topic,data,at=inbox.get(timeout=260)
        if topic!=CHECK+'ready' or time.monotonic()-at>1:
            raise RuntimeError('stale session')
        session=data.decode('ascii')
        orders=plan(session,a.inspect_supply,a.camera_action or 'observe',a.supply_mode)
        (a.out/'plan.json').write_text(json.dumps(orders,indent=2))
        leg=0
        digest=send(orders[0])
        result,views,state={}, {}, {}
        accepted=False
        photos=0
        while True:
            key,body,when=inbox.get(timeout=95 if a.supply_mode=='to-milk' else 35)
            if key in (CHECK+'photo',CHECK+'after') and body.startswith(b'\x89PNG'):
                if key==CHECK+'photo' and (a.camera_action=='aim' or a.supply_mode in ('load','to-milk')):
                    (a.out/('view%02d.png'%photos)).write_bytes(body)
                    photos+=1
                (a.out/(key.split('/')[-1]+'.png')).write_bytes(body)
                continue
            msg=json.loads(body)
            with (a.out/'telemetry.jsonl').open('a') as f:
                f.write(json.dumps([key,msg])+'\n')
            if key in (CHECK+'accepted',CHECK+'result'):
                # A stationary operation can fail before the receiver decodes an order ID.
                needs_id = key==CHECK+'accepted' or leg==1 or 'order_id' in msg
                if (msg.get('session')!=session or msg.get('order_sha256')!=digest or
                        (needs_id and msg.get('order_id')!=orders[leg]['order_id'])):
                    raise ValueError('receipt mismatch')
                (a.out/(key.split('/')[-1]+'.json')).write_text(json.dumps(msg,indent=2))
                print(key,msg['stage'],msg.get('reason'),msg.get('motor_frames'),flush=True)
                if key==CHECK+'result':
                    if msg['stage']=='done' and not (len(orders)==2 and leg==1 and confirmed(orders[1],state,result,views)):
                        raise RuntimeError('unconfirmed unloading')
                    return
                accepted = True
            if msg.get('order_id')!=orders[leg]['order_id']:
                continue
            if key==BASE+'task':
                result=msg
            elif key==BASE+'shelf':
                views[msg['phase']]=msg
            elif key==BASE+'state':
                state=msg
            elif key==CHECK+'loaded' and leg==0 and len(orders)==2:
                if not accepted or time.monotonic()-when>1 or not confirmed(orders[0],msg['state'],result,views):
                    raise RuntimeError('load not confirmed')
                leg=1
                accepted=False
                result,views,state={}, {}, {}
                digest=send(orders[1])
    finally:
        c.disconnect()
        c.loop_stop()


if __name__=='__main__':
    main()
