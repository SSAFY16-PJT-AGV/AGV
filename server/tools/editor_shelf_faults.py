"""Negative controls for editor_shelf_demo. Only runs with its private simulation."""
import json
import os
from pathlib import Path
from contextlib import closing
import sqlite3
import time
import uuid

from server.tools import team_shelf_rendered_restart_test as demo


def serve():
    """Intercept a copy of one kind of incoming frame in this test child only."""
    from server.team_shelf_web_adapter import TeamShelfActionSession
    from server.tools.team_shelf_rendered_reroute_restart_test import serve as start_server
    fault = os.environ['TEST_PHASE']
    if (fault not in ('world', 'slot', 'reply') or os.environ['MQTT_HOST'] != '127.0.0.1'
            or os.environ['AGV_TWIN_EDITOR_MODE'] != 'SIMULATION'):
        raise ValueError('requires an isolated editor test')
    folder = Path(os.environ['AGV_ORDER_PERSIST_DIR']).parent
    receive = TeamShelfActionSession.receive
    replacement = uuid.uuid4().hex

    def incoming(self, client, message, now=None):
        kind = message.get('type')
        if fault == 'reply' and kind == 'team.shelf.action.result.v1':
            (folder/'injected').touch()
            return True  # discard the reply before it reaches the action handler
        if fault in ('world', 'slot') and kind == 'team.shelf.snapshot.v1':
            data = dict(message['data'])
            if fault == 'world':
                data['world_id'] = replacement
            else:
                slots = list(data['slots'])
                if slots[4]['product_type'] != 'milk':
                    raise ValueError('expected the verified milk transfer')
                slots[4] = dict(slots[4], state='empty', product_type=None)
                data['slots'] = slots
            message = dict(message, data=data)
            (folder/'injected').touch()
        return receive(self, client, message, now)

    TeamShelfActionSession.receive = incoming
    start_server()


def exercise(fault, folder, children, start, events, wait, capture):
    from server.tools.editor_shelf_demo import approve, read
    expected = 1 if fault == 'reply' else 2
    rid = approve('milk', uuid.uuid4().hex)
    if fault != 'reply':
        wait(lambda: demo.order_done(rid), 'initial milk transfer', 45)
        if fault == 'broker':
            broker = children.pop('broker')
            demo.stop_process(broker)
        else:
            demo.stop_process(children.pop('server'))
            start(fault)
    if fault != 'broker':
        wait(lambda: (folder/'injected').exists(), 'test frame did not arrive', 20)

    def blocked():
        row = read('status')
        if row.get('accepting_orders') is not False or row.get('accepting_queued_orders') is not False:
            return None
        if fault == 'broker':
            return row if broker.poll() is not None and row['connected'] is False else None
        if fault == 'reply':
            # A suspended controller stops refreshing its observations. Require
            # durable uncertain ownership in addition to both admission gates.
            path = folder/'state/team-slots.sqlite3'
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
                outcome = db.execute('SELECT a.phase,a.state,o.state FROM actions a JOIN orders o '
                                     'ON a.request_id=o.request_id WHERE o.request_id=?',(rid,)).fetchall()
            return row if outcome == [('pick','unknown','unknown')] else None
        if row.get('stale'):
            return None
        return row if row.get('recovery_required') and events('disconnected') else None

    wait(blocked, 'unexpected admission during ' + fault, 35)
    print('BLOCKED', fault, folder.name, flush=True)
    capture('blocked')
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline and not (folder/'next').exists():
        time.sleep(.25)
    status = wait(blocked, 'block was lost', 5)
    actions = events('applied')
    if (actions != events('dispatch') or len(actions) != expected
            or len({a['action_id'] for a in actions}) != expected
            or any(a['request_id'] != rid for a in actions)):
        raise ValueError('duplicate or unexpected action')
    activity = read('activity')
    if activity['verified'] and any(o['status']=='completed' for o in activity['orders']):
        raise ValueError('unverified result presented as confirmed')
    result = dict(fault=fault, request_id=rid, status=status, activity=activity,
                  actions=actions, passed=True)
    (folder/'fault.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    print('PASS', fault, flush=True)


if __name__ == '__main__':
    serve()
