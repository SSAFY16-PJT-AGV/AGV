"""Team AGV-Logistics operation_log_store.py (a80de5a), bound to verified live legs."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from server.live_twin import PRODUCTS, SHELVES


class OperationLogStore:
    def __init__(self, path, robot_map, *, monotonic=time.monotonic, source='live'):
        self.path = Path(path).resolve()
        self.source = source
        self.robot_map = dict(robot_map)
        self.run_id = uuid4().hex
        self.monotonic = monotonic
        self.started = monotonic()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS operation_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
                timestamp TEXT NOT NULL, run_id TEXT NOT NULL, agv_id TEXT NOT NULL,
                event_type TEXT NOT NULL, current_node TEXT, target_node TEXT,
                product_type TEXT, shelf_id TEXT, source TEXT NOT NULL,
                message TEXT NOT NULL, elapsed REAL NOT NULL)''')

    def record_movement(self, db, order_id, robot, target):
        """A moving status with progress is not evidence of the final stop."""
        db.execute('''INSERT INTO operation_logs(
            event_id,timestamp,run_id,agv_id,event_type,current_node,target_node,
            product_type,shelf_id,source,message,elapsed)
            VALUES(?,?,?,?,'MOVE',NULL,?,NULL,NULL,?,?,?) ON CONFLICT(event_id) DO NOTHING''',
                   (order_id + ':motion', datetime.now(timezone.utc).isoformat(), self.run_id,
                    self.robot_map[robot], target, self.source, f'{target} 방향 주행 상태 수신',
                    round(self.monotonic() - self.started, 3)))

    def record(self, db, order_id, *, failed=False):
        """Use only the journal's terminal transition, never a publish or raw MQTT result."""
        robot, route, state, phase = db.execute(
            'SELECT robot,route,state,phase FROM live_legs WHERE order_id=?', (order_id,)).fetchone()
        order = json.loads(route)
        action = order['action_at_end']
        start, end = order['nodes'][0], order['nodes'][-1]
        product = PRODUCTS.get(action.get('product_type'))
        shelf = SHELVES.get(action.get('shelf'))
        slot = action.get('slot_id')
        if slot is not None:
            shelf = SHELVES['N%02d' % ((slot - 1) // 4 + 1)]
        # Timestamps refer to corroboration. Publication is not evidence of departure.
        events = []
        if state == 'finished':
            events.extend([('departure', 'DEPARTURE', start, f'{start} 출발 확인'),
                           ('arrival', 'ARRIVAL', end, f'{end} 도착 확인')])
        elif (phase == 'move' and state == 'blocked'
              and db.execute('SELECT 1 FROM operation_logs WHERE event_id=?',
                             (order_id + ':motion',)).fetchone()):
            events.append(('unconfirmed', 'MOVE_UNCONFIRMED', None,
                           f'{end} 도착 미확인 · 현장 정차 확인 필요'))
        if action['type'] in ('pick', 'place') and state in ('finished', 'blocked'):
            verb = '집기' if action['type'] == 'pick' else '적재'
            outcome, label = ('SUCCESS', '성공') if state == 'finished' else (
                ('FAILED', '실패') if failed else ('UNCONFIRMED', '결과 미확인'))
            # Never imply arrival for a blocked leg with an unknown final position.
            node = end if state == 'finished' else None
            events.append(('result', action['type'].upper() + '_' + outcome, node,
                           f'{product} {verb} {label} · {shelf} {(slot - 1) % 4 + 1}번'))
        stamp = datetime.now(timezone.utc).isoformat()
        elapsed = round(self.monotonic() - self.started, 3)
        db.executemany('''INSERT INTO operation_logs(
            event_id,timestamp,run_id,agv_id,event_type,current_node,target_node,
            product_type,shelf_id,source,message,elapsed)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO NOTHING''',
            [(f'{order_id}:{key}', stamp, self.run_id, self.robot_map[robot], kind,
              node, end, product, shelf, self.source, message, elapsed)
             for key, kind, node, message in events])

    def recent(self, limit=20):
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                'SELECT timestamp,agv_id,event_type,message FROM operation_logs ORDER BY id DESC LIMIT ?',
                (limit,))]

    def query(self, after_id=0, limit=200, agv_id=None, event_type=None, run_id=None):
        clauses, args = ['id > ?'], [after_id]
        for key, value in [('agv_id', agv_id), ('event_type', event_type), ('run_id', run_id)]:
            if value is not None:
                clauses.append(key + ' = ?')
                args.append(value)
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(r) for r in db.execute(
                'SELECT * FROM operation_logs WHERE ' + ' AND '.join(clauses) + ' ORDER BY id LIMIT ?',
                (*args, limit + 1))]
        more = len(rows) > limit
        rows = rows[:limit]
        return {'logs': rows, 'next_after_id': rows[-1]['id'] if rows else after_id, 'has_more': more}
