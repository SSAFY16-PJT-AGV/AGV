"""Isolated rendered reroute test. Missing evidence always fails the run."""
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid
from contextlib import closing

from server.tools import team_shelf_rendered_restart_test as demo

PAIRS = {'pickup': ('juice', 'milk'), 'delivery': ('egg', 'juice')}
SLOTS = {'milk': (1, 5), 'tissue': (2, 9), 'egg': (3, 13), 'juice': (4, 17)}


def verify_run(before, restored, actions, reroute_rows, phase):
    if phase not in PAIRS or before != restored or not before.get('world_id'):
        raise ValueError('world, order keys, slots or pose changed')
    robots = before['robots']
    if set(robots) != {'AGV_01', 'AGV_02'} or len(before['keys']) != 2:
        raise ValueError('two robot states and order keys required')
    for robot in robots.values():
        if (robot.get('carrying') is not False or robot.get('interpolating') is not False or
                not all(type(robot.get(k)) in (float, int) and math.isfinite(robot[k]) for k in ('x', 'y', 'yaw'))):
            raise ValueError('missing stopped, empty pose')
    slots = before['slots']
    if [s[0] for s in slots] != list(range(1, 25)):
        raise ValueError('invalid slot set')
    requests = set(before['keys'].values())
    if (len(requests) != 2 or requests != {a['request_id'] for a in actions} or
            not all(requests)):
        raise ValueError('actions do not belong to the two submitted requests')
    if not any(task.endswith(phase) and steps >= (2 if phase == 'pickup' else 1) and request in requests
               for task, steps, request in reroute_rows):
        raise ValueError('missing completed reroute in requested phase')
    if (len(actions) != 4 or len({a['action_id'] for a in actions}) != 4 or
            any(not a['action_id'] or a['world_id'] != before['world_id'] for a in actions) or
            {a['agv_id'] for a in actions} != set(robots)):
        raise ValueError('unexpected action count, identity or world')
    for product in PAIRS[phase]:
        src, dst = SLOTS[product]
        pair = [a for a in actions if a['product_type'] == product]
        if ([(a['action'], a['slot_id']) for a in pair] != [('pick', src), ('place', dst)]
                or pair[0]['agv_id'] != pair[1]['agv_id'] or pair[0]['request_id'] != pair[1]['request_id']
                or tuple(slots[src - 1][1:]) != ('empty', None)
                or tuple(slots[dst - 1][1:]) != ('occupied', product)):
            raise ValueError('wrong shelf transaction')
    return True


def command(python, env, phase):
    env.update(AGV_ORDER_AUTO_REROUTE='1', TEST_PHASE=phase or 'restored')
    return [python, '-c', 'from server.tools.team_shelf_rendered_reroute_restart_test import serve; serve()']


def serve():
    """Instrument this child process only. Never override the reservation checks."""
    import uvicorn
    from server.order_product_control import ProductControlEngine
    from server.team_shelf_web_adapter import TeamShelfSimInventory
    phase = os.environ['TEST_PHASE']
    log = Path(os.environ['AGV_ORDER_PERSIST_DIR']).parent / (phase + '-snapshots.jsonl')
    apply = TeamShelfSimInventory.apply_snapshot
    tick = ProductControlEngine.tick_recoverable
    start = None
    at_junction = None

    def capture(self, owner, data):
        accepted = apply(self, owner, data)
        if accepted:
            with log.open('a', encoding='utf-8') as out:
                print(json.dumps(data), file=out)
        return accepted

    def contend(self, dt):
        nonlocal start, at_junction
        state = self.snapshot()
        if (phase == 'pickup' and os.getenv('TEST_EDITOR_PICKUP') == '1' and self.ROBOT == 'sim-r1'
                and self._current_leg == 'delivery' and state.get('current_node') == 'J03'):
            # Give HTTP approval a reproducible window after the pickup spur clears.
            if at_junction is None:
                at_junction = time.monotonic()
            if time.monotonic() - at_junction < .85:
                return state
        if self._current_leg == 'delivery' and state.get('current_node') == 'N04':
            if start is None:
                start = time.monotonic()
            if time.monotonic() - start < 60:
                try:
                    with closing(sqlite3.connect(self.runtime.path)) as db:
                        if any(task.endswith(phase) for task, in db.execute('SELECT task_id FROM sim_reroute_finishes')):
                            start = -1e10
                except sqlite3.OperationalError:
                    pass
                if start >= 0:
                    return state
        return tick(self, dt)

    TeamShelfSimInventory.apply_snapshot = capture
    if phase in PAIRS and not (phase == 'delivery' and os.getenv('TEST_EDITOR_DELIVERY') == '1'):
        ProductControlEngine.tick_recoverable = contend
    uvicorn.run('server.order_demo_app:app', host='127.0.0.1', port=8000, workers=1, proxy_headers=False)


def evidence(folder, phase, keys):
    slots, _ = demo.slot_data(folder)
    try:
        data = json.loads((folder / (phase + '-snapshots.jsonl')).read_text(encoding='utf-8').splitlines()[-1])
    except (IndexError, json.JSONDecodeError, FileNotFoundError):
        return None
    if sorted((s['slot_id'], s['state'], s['product_type']) for s in data['slots']) != slots:
        return None
    robots = {r['agv_id']: r for r in data['robots']}
    if any(r['carrying'] or r['interpolating'] for r in robots.values()):
        return None
    return dict(world_id=data['world_id'], slots=slots, robots=robots,
                keys={k: demo.lookup_key(k)['request_id'] for k in keys},
                poses=demo.poses(demo._get('/order-demo/api/status')))


def exercise(args, children, folder, restart, result):
    def actions():
        return [m['data'] for m in demo.read_unreal_messages(folder / 'unreal.log')
                if m.get('type') == 'team.shelf.action.v1']

    def wait(fn, message):
        return demo._wait(fn, args.order_timeout, message, children)

    game = children['unreal'].pid
    orders = {uuid.uuid4().hex: p for p in PAIRS[args.phase]}
    keys = {key: demo.post_once(product, key) for key, product in orders.items()}
    for rid in keys.values():
        wait(lambda: demo.order_done(rid), 'first batch timed out')
    before = wait(lambda: evidence(folder, args.phase, keys), 'no matching UE snapshot before restart')
    if before['keys'] != keys:
        raise ValueError('lost original request key')
    with closing(sqlite3.connect((folder / 'state/simulation.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
        finishes = db.execute('SELECT f.task_id, COUNT(s.seq) FROM sim_reroute_finishes f '
                          'LEFT JOIN sim_reroute_multi_steps s ON s.task_id=f.task_id GROUP BY f.task_id').fetchall()
    initial = actions()
    slot_db, = folder.rglob('team-slots.sqlite3')
    with closing(sqlite3.connect(slot_db.as_uri() + '?mode=ro', uri=True)) as db:
        bindings = {task: (request, action) for task, request, action in db.execute(
            'SELECT b.engine_order_id,a.request_id,a.action_id FROM action_bindings b '
            'JOIN actions a ON b.slot_action_id=a.action_id')}
    rows = [(task, steps, bindings[task][0]) for task, steps in finishes if task in bindings
            and any((a['request_id'], a['action_id']) == bindings[task] for a in initial)]
    result.update(before=before, actions=initial, reroutes=rows)
    verify_run(before, before, initial, rows, args.phase)
    restart()
    restored = wait(lambda: evidence(folder, 'restored', keys), 'no restored UE snapshot')
    result.update(restored=restored)
    if children['unreal'].pid != game or actions() != initial or not all(demo.order_done(r) for r in keys.values()):
        raise ValueError('game replaced, action replayed or order lost')
    verify_run(before, restored, actions(), rows, args.phase)
    follow = demo.post_once('tissue', uuid.uuid4().hex)
    wait(lambda: demo.order_done(follow), 'follow-up timed out')
    final = actions()
    slots, _ = demo.slot_data(folder)
    if (final[:4] != initial or [(a['product_type'], a['action'], a['slot_id']) for a in final[4:]]
            != [('tissue', 'pick', 2), ('tissue', 'place', 9)] or len({a['action_id'] for a in final}) != 6
            or slots[1] != (2, 'empty', None) or slots[8] != (9, 'occupied', 'tissue')):
        raise ValueError('follow-up did not apply exactly once')
    result.update(final_actions=final, final_slots=slots, follow_up=follow)


if __name__ == '__main__':
    demo.main(sys.modules[__name__])
