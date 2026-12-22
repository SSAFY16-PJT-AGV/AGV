"""Attach one private simulation to the open AGVView Replay editor, without a build."""
import argparse
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import sysconfig
import time
from urllib.request import Request
import uuid

from server.tools import team_shelf_rendered_reroute_restart_test as check
from server.tools import team_shelf_rendered_restart_test as demo
from server.tools.twin_multi_test import isolated_environment

ROOT = demo.ROOT
BASE = ROOT.parent / 'AGV-editor' / 'Saved'
API = '/order-demo/api/'


def read(name):
    return demo._get(API + name)


def post(name, body, key=None):
    headers = {'Origin': 'http://127.0.0.1:8000', 'Content-Type': 'application/json'}
    if key:
        headers['Idempotency-Key'] = key
    request = Request('http://127.0.0.1:8000' + API + name, data=json.dumps(body).encode(), headers=headers)
    with demo.HTTP.open(request, timeout=8) as response:
        return json.load(response)


def approve(product, key):
    capture = post('synthetic-shortages', {'threshold': 1})
    if capture['products'][product]['status'] != 'shortage':
        raise ValueError('a verified shortage is required')
    result = post('synthetic-replenishment', dict(product_id=product, approved=True, threshold=1), key)
    return result['request_id']


def reroutes(folder, actions):
    with closing(sqlite3.connect((folder/'state/simulation.sqlite3').as_uri()+'?mode=ro', uri=True)) as db:
        finishes = db.execute('SELECT f.task_id, COUNT(s.seq) FROM sim_reroute_finishes f '
                              'LEFT JOIN sim_reroute_multi_steps s ON s.task_id=f.task_id GROUP BY f.task_id').fetchall()
    slot_db, = folder.rglob('team-slots.sqlite3')
    with closing(sqlite3.connect(slot_db.as_uri()+'?mode=ro', uri=True)) as db:
        bindings = {task: (rid, aid) for task, rid, aid in db.execute(
            'SELECT b.engine_order_id,a.request_id,a.action_id FROM action_bindings b '
            'JOIN actions a ON b.slot_action_id=a.action_id')}
    valid = {(a['request_id'], a['action_id']) for a in actions}
    return [(task, steps, bindings[task][0]) for task, steps in finishes if bindings.get(task) in valid]


def delivery_fixture(examples, folder):
    """Preserve V3 geometry. Give the two simulated jobs distinct approach lanes."""
    from server.team_shelf_web_mapping import load_team_shelf_mapping
    config = examples/'field_unreal_v3_sim.json'
    projection = json.loads((examples/'mat_ssafy_v3_unreal_sim.json').read_bytes())
    settings = json.loads(config.read_bytes())
    settings['field_map_file'] = str((examples / settings['field_map_file']).resolve())
    settings['robots']['sim-r2'] = dict(node='J03',incoming_edge='E3~r')
    path = folder/'delivery.json'
    path.write_text(json.dumps(settings),encoding='utf8')
    load_team_shelf_mapping(path,projection)
    return path


def run(args):
    folder = BASE / 'Sessions' / uuid.uuid4().hex
    flag = BASE / 'RefreshView.flag'
    if not (BASE / 'Logs/AGVView.log').is_file() or not (args.broker_deps / 'amqtt').is_dir():
        raise RuntimeError('Open AGVView in Replay and check the isolated broker dependencies')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 8000))
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    folder.mkdir(parents=True)
    print('Session',folder.name,args.phase,flush=True)
    marker = 'SIMULATION ' + folder.name
    token = secrets.token_urlsafe(32)
    clean = isolated_environment({k:v for k,v in os.environ.items() if not k.upper().startswith('AGV_')})
    examples = ROOT / 'server/examples'
    config = dict(clean, PYTHONPATH=os.pathsep.join([sysconfig.get_paths()['purelib'],str(ROOT)]),
                  TEMP=str(folder), TMP=str(folder), MQTT_HOST='127.0.0.1', MQTT_PORT=str(port),
                  AGV_ORDER_DEMO_ENABLED='1', AGV_ORDER_COORDINATED='1', AGV_ORDER_FLEET='1',
                  AGV_ORDER_SHELF_SYNC='1', AGV_ORDER_TEAM_SHELVES='1', AGV_TWIN_WEBSOCKET='1',
                  AGV_ORDER_TEAM_WORLD_REGISTRY=str(folder/'worlds.sqlite3'), AGV_ORDER_PERSIST_DIR=str(folder/'state'),
                  AGV_ORDER_DEMO_MAP=str(examples/'mat_ssafy_v3_unreal_sim.json'),
                  AGV_ORDER_FIELD_CONFIG=str(examples/'field_unreal_v3_sim.json'),
                  AGV_TWIN_UNREAL_TOKEN=token, AGV_OBSERVATION_API_TOKEN=token, AGV_TWIN_EDITOR_MODE='SIMULATION',
                  AGV_TWIN_ROBOT_MAP=json.dumps({'sim-r1':'AGV_01','sim-r2':'AGV_02'}))
    # Windows venv redirectors create another PID, which cannot be verified as the listener.
    python = getattr(sys,'_base_executable',sys.executable)
    if args.phase == 'delivery':
        config['AGV_ORDER_FIELD_CONFIG'] = str(delivery_fixture(examples,folder))
        config['TEST_EDITOR_DELIVERY'] = '1'
    if args.phase == 'pickup':
        config['TEST_EDITOR_PICKUP'] = '1'
    children = {}

    def child(name, command, env):
        log = folder / (name+'.log')
        with log.open('w',encoding='utf8') as out:
            proc = subprocess.Popen(command,cwd=ROOT,env=env,stdout=out,stderr=out,
                                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        cleanup.callback(demo.stop_process,proc)
        return proc,log

    def start(phase):
        env = dict(config)
        command = check.command(python,env,phase)
        if phase in ('world', 'slot', 'reply'):
            command = [python, '-m', 'server.tools.editor_shelf_faults']
        server,log = child(phase,command,env)
        children['server'] = server
        demo.wait_for_demo(server,log)

    def events(kind):
        path = folder/'editor.jsonl'
        if not path.exists():
            return []
        entries = [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.endswith('}')]
        if any(e['type']=='unconfirmed' for e in entries):
            raise RuntimeError('editor could not confirm transaction')
        return [e['data'] for e in entries if e['type']==kind]

    def wait(fn,label,timeout=140):
        return demo._wait(fn,timeout,label,children)

    def capture(name):
        (folder/'capture').write_text(name,encoding='ascii')
        wait(lambda: (folder/(name+'.png')).is_file(),name+' screenshot',15)
        print(name,flush=True)

    def ready():
        return read('status').get('accepting_orders') and events('snapshot')

    def reset():
        (folder/'end').touch()
        if flag.is_file() and flag.read_text(encoding='utf8').strip()==marker:
            flag.write_text('REPLAY',encoding='ascii')

    def save():
        (folder/'result.json').write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf8')

    with ExitStack() as cleanup:
        broker,blog = child('broker',[python,'-c',demo.BROKER_SCRIPT,str(port)],
                            dict(clean,PYTHONPATH=str(args.broker_deps.resolve())))
        children['broker'] = broker
        demo.wait_for_ready_log(broker,blog,'[AGV_ISOLATED_BROKER_READY]:'+str(broker.pid),'broker')
        start('reply' if args.fault == 'reply' else args.phase)
        if args.record:
            (folder/'record').touch()
        cleanup.callback(reset)
        keyfile = folder/'.env'
        with keyfile.open('x',encoding='ascii') as f:
            f.write(token)
        cleanup.callback(keyfile.unlink,missing_ok=True)
        flag.write_text(marker,encoding='ascii')
        wait(ready,'editor handshake failed',35)
        keyfile.unlink(missing_ok=True)
        print('Ready http://127.0.0.1:8000/order-demo/',flush=True)
        if args.fault:
            from server.tools.editor_shelf_faults import exercise
            exercise(args.fault, folder, children, start, events, wait, capture)
            return
        if args.phase == 'manual':
            deadline = time.monotonic()+args.minutes*60
            while time.monotonic()<deadline and not (folder/'end').exists():
                if any(proc.poll() is not None for proc in children.values()):
                    raise RuntimeError('isolated process exited')
                time.sleep(.5)
            return
        result = dict(phase=args.phase,session=folder.name,editor=events('start'),passed=False,
                      initial_inventory=read('inventory'),requests={},origin='synthetic-replenishment')
        cleanup.callback(save)
        capture('initial')
        keys = result['requests']
        pair = check.PAIRS[args.phase]
        for index,product in enumerate(pair[::-1] if args.phase == 'delivery' else pair):
            if index:
                if args.phase == 'delivery':
                    wait(lambda: demo.order_done(next(iter(keys.values()))),'delivery detour')
                    result['detour_occupancy'] = wait(lambda: read('map')['occupancy'],'post-detour map',5)
                    wait(ready,'confirmed slot snapshot',8)
                else:
                    wait(lambda: any(r['current_node']=='J03' for r in read('status')['robots'])
                         and events('applied'),'contention point')
            key = uuid.uuid4().hex
            keys[key] = approve(product,key)
            print('approved',product,keys[key],flush=True)
        for rid in keys.values():
            wait(lambda: demo.order_done(rid),'order '+rid)
        wait(lambda: len(events('applied'))==4,'four applied actions')
        capture('before')
        initial = events('dispatch')
        before = wait(lambda: check.evidence(folder,args.phase,keys),'snapshot before restart',20)
        rows = reroutes(folder,initial)
        result.update(before=before,actions=initial,reroutes=rows,orders=read('orders'),
                      before_inventory=read('inventory'))
        save()
        check.verify_run(before,before,initial,rows,args.phase)
        if initial!=events('applied') or before['keys']!=keys:
            raise ValueError('initial apply or keys did not match')
        demo.stop_process(children.pop('server'))
        start('restored')
        wait(ready,'same world did not recover',35)
        restored = wait(lambda: check.evidence(folder,'restored',keys),'snapshot after restart',20)
        capture('restored')
        result.update(restored=restored,restored_inventory=read('inventory'))
        check.verify_run(before,restored,events('dispatch'),rows,args.phase)
        if (events('applied')!=initial or events('start')!=result['editor']
                or not all(demo.order_done(r) for r in keys.values())):
            raise ValueError('world replaced, action repeated or order missing')
        follow = approve('tissue',uuid.uuid4().hex)
        wait(lambda: demo.order_done(follow),'follow-up tissue')
        capture('final')
        final = events('dispatch')
        slots,_ = demo.slot_data(folder)
        if (final[:4]!=initial or final!=events('applied') or len({a['action_id'] for a in final})!=6
                or [(a['product_type'],a['action'],a['slot_id']) for a in final[4:]]
                   != [('tissue','pick',2),('tissue','place',9)]
                or slots[1]!=(2,'empty',None) or slots[8]!=(9,'occupied','tissue')):
            raise ValueError('incorrect follow-up transfer')
        def confirmed_history():
            data = read('activity')
            result['activity'] = data
            return data if data['verified'] else None

        activity = wait(confirmed_history,'no fresh web observation',10)
        if (len(activity['orders']) != 3 or
                any(not o['approved'] or o['status'] != 'completed' or len(o['changes']) != 2
                    for o in activity['orders']) or
                {a['action_id'] for o in activity['orders'] for a in o['actions']} != {a['action_id'] for a in final}):
            raise ValueError('web activity differs from editor actions')
        result.update(passed=True,activity=activity,follow_up=follow,final_actions=final,final_slots=slots,
                      metrics=read('metrics'),final_orders=read('orders'),inventory=read('inventory'))
        print('PASS',args.phase,rows,flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase',choices=['manual',*check.PAIRS],default='manual')
    parser.add_argument('--broker-deps',type=Path,default=ROOT/'.venv/broker-deps')
    parser.add_argument('--minutes',type=int,default=30)
    parser.add_argument('--record',action='store_true')
    parser.add_argument('--fault', choices=['world','slot','reply','broker'])
    args = parser.parse_args()
    if args.fault and (args.phase != 'manual' or args.record):
        parser.error('use one fault per isolated run without recording')
    run(args)
