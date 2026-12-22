"""Passive receipt journal. A trusted caller supplies bindings, never MQTT."""
import hashlib
import json
import math
import sqlite3
import threading

MAP = 'mat_ssafy_v3@v0'
ROBOTS = ('physical-1', 'physical-2')
TOPICS = tuple('agv/%s/%s' % (rid, kind) for rid in ROBOTS for kind in ('task', 'shelf'))


def _unique(fields):
    data = dict(fields)
    if len(data) != len(fields):
        raise ValueError('duplicate JSON key')
    return data


def _id(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and bool(value.strip())


class PhysicalTaskInbox:
    topics = TOPICS

    def __init__(self, path):
        self.lock = threading.RLock()
        self.active = {}
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS receipts(
            robot TEXT, session TEXT, event TEXT, topic TEXT, map TEXT, oid TEXT,
            received REAL, digest TEXT, body TEXT, conflict INTEGER DEFAULT 0,
            PRIMARY KEY(robot,session,event))""")
        self.db.execute('CREATE INDEX IF NOT EXISTS receipt_order ON receipts(robot,session,oid)')
        self.db.execute("""CREATE TABLE IF NOT EXISTS conflicting_reports(
            robot TEXT, session TEXT, oid TEXT, event TEXT, digest TEXT,
            PRIMARY KEY(robot,session,oid,event,digest))""")

    def close(self):
        with self.lock:
            self.db.close()

    def bind(self, robot_id, session, order_id):
        if robot_id not in ROBOTS or not _id(session) or not _id(order_id):
            raise ValueError('invalid physical binding')
        with self.lock:
            self.active[robot_id] = (session, order_id)

    def disconnect(self):
        with self.lock:
            self.active.clear()

    def observe_live(self, robot, kind, value):
        """Network observations may revoke a binding but can never establish it."""
        with self.lock:
            current = self.active.get(robot)
            if not current:
                return
            if kind == 'state':
                reported = (value.get('robot_session'), value.get('order_id'))
                if value.get('map_id') != MAP or reported != current:
                    self.active.pop(robot, None)
            elif kind == 'conn' and value == 'offline':
                self.active.pop(robot, None)

    def ingest(self, topic, payload, *, retained, received_at):
        if (retained is not False or topic not in TOPICS or not isinstance(payload, bytes)
                or len(payload) > 65536 or type(received_at) not in (float, int)):
            return 'rejected'
        robot, kind = topic.split('/')[1:]
        try:
            data = json.loads(payload.decode('utf-8'), object_pairs_hook=_unique)
            session, oid, eid = data['robot_session'], data['order_id'], data['event_id']
            if (not all(map(_id, (session, oid, eid))) or data['map_id'] != MAP or
                    type(data['ts']) not in (float, int) or not math.isfinite(received_at) or
                    not math.isfinite(data['ts']) or received_at < 0 or data['ts'] < 0):
                return 'rejected'
            if kind == 'task':
                if data['type'] != 'task_result' or data['result'] not in ('done', 'failed'):
                    return 'rejected'
            elif data['type'] != 'shelf_state' or data['phase'] not in ('before', 'after'):
                return 'rejected'
            body = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
            digest = hashlib.sha256(body.encode()).hexdigest()
        except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
            return 'rejected'
        key = (robot, session, eid)
        with self.lock, self.db:
            if self.active.get(robot) != (session, oid):
                return 'rejected'
            row = self.db.execute('SELECT topic,digest,conflict FROM receipts WHERE robot=? AND session=? AND event=?',
                                  key).fetchone()
            if row:
                if row == (topic, digest, 0):
                    return 'duplicate'
                self.db.execute('UPDATE receipts SET conflict=1 WHERE robot=? AND session=? AND event=?', key)
                self.db.execute('INSERT OR IGNORE INTO conflicting_reports VALUES (?,?,?,?,?)',
                                (robot, session, oid, eid, digest))
                return 'conflict'
            self.db.execute('INSERT INTO receipts VALUES (?,?,?,?,?,?,?,?,?,0)',
                            (*key, topic, MAP, oid, received_at, digest, body))
            return 'accepted'

    def pair(self, robot, session, oid):
        """Require exactly one result and an independent matching after message."""
        with self.lock:
            if self.active.get(robot) != (session, oid):
                return None
            if self.db.execute('SELECT 1 FROM conflicting_reports WHERE robot=? AND session=? AND oid=?',
                               (robot, session, oid)).fetchone():
                return None
            found = {}
            for body, conflict in self.db.execute(
                    'SELECT body,conflict FROM receipts WHERE robot=? AND session=? AND oid=?',
                    (robot, session, oid)):
                data = json.loads(body)
                kind = 'task' if data['type'] == 'task_result' else data['phase']
                if conflict or kind in found:
                    return None
                found[kind] = data
            task, after = found.get('task'), found.get('after')
            if (not task or not after or task['result'] != 'done' or after.get('seen') is not True
                    or after.get('wrong_shelf', True) is not None):
                return None
            view = {k: after.get(k) for k in ('shelf', 'seen', 'wrong_shelf', 'slots')}
            if (view == task.get('shelf_state') and task.get('shelf') == after.get('shelf')
                    and isinstance(view['slots'], list) and len(view['slots']) == 4):
                return task, after
            return None
