"""Offline handoff ledger, independent of simulated inventory and reservations."""
import sqlite3


class PhysicalTaskStore:
    def __init__(self, inbox):
        self.inbox, self.db, self.lock = inbox, inbox.db, inbox.lock
        with self.lock, self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                    oid TEXT PRIMARY KEY, request TEXT, robot TEXT, session TEXT,
                    op TEXT, slot INTEGER, product TEXT, stop TEXT, status TEXT,
                    UNIQUE(request,op));
                CREATE TABLE IF NOT EXISTS slots(sid INTEGER PRIMARY KEY, item TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cargo(robot TEXT PRIMARY KEY, request TEXT, session TEXT, item TEXT);
                CREATE TABLE IF NOT EXISTS claims(kind TEXT, name TEXT, robot TEXT, PRIMARY KEY(kind,name));
                UPDATE jobs SET status='unknown' WHERE status='pending';
            """)
            self.inbox.disconnect()

    def seed(self, inventory):
        with self.lock, self.db:
            if self.db.execute('SELECT 1 FROM jobs').fetchone():
                raise ValueError('cannot reseed active inventory')
            self.db.executemany('INSERT INTO slots VALUES (?,?)', inventory.items())

    def _value(self, query, param):
        with self.lock:
            row = self.db.execute(query, (param,)).fetchone()
            return row[0] if row else None

    def item(self, sid):
        return self._value('SELECT item FROM slots WHERE sid=?', sid)

    def cargo(self, robot):
        return self._value('SELECT item FROM cargo WHERE robot=?', robot)

    def status(self, oid):
        return self._value('SELECT status FROM jobs WHERE oid=?', oid)

    def claims(self):
        with self.lock:
            return set(self.db.execute('SELECT kind,name FROM claims'))

    def reserve(self, robot, session, request, order, resources):
        action = order['action_at_end']
        op, sid, item = action['type'], action['slot_id'], action['item']
        oid = order['order_id']
        try:
            with self.lock, self.db:
                self.db.execute('BEGIN IMMEDIATE')
                if self._value("SELECT 1 FROM jobs WHERE robot=? AND status!='done'", robot):
                    return False
                if self._value('SELECT 1 FROM receipts WHERE oid=?', oid):
                    return False
                previous = self.db.execute("SELECT session,stop,request,op FROM jobs WHERE robot=? "
                                           "ORDER BY rowid DESC LIMIT 1", (robot,)).fetchone()
                if previous and previous[:2] != (session, order['nodes'][0]):
                    return False
                if op == 'unload' and (not previous or previous[2:] != (request, 'load')):
                    return False
                carried = self.db.execute('SELECT request,session,item FROM cargo WHERE robot=?', (robot,)).fetchone()
                if op == 'load':
                    if carried or self.item(sid) != item:
                        return False
                elif carried != (request, session, item) or self.item(sid) != 'empty':
                    return False
                self.db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,'pending')",
                                (oid, request, robot, session, op, sid, item, order['released_until']))
                for kind, name in resources:
                    row = self.db.execute('SELECT robot FROM claims WHERE kind=? AND name=?',
                                          (kind, name)).fetchone()
                    if row and row[0] != robot:
                        raise sqlite3.IntegrityError('resource already reserved')
                    self.db.execute('INSERT OR IGNORE INTO claims VALUES(?,?,?)', (kind, name, robot))
        except sqlite3.IntegrityError:
            return False
        return True

    def rear_clear(self, oid, resources):
        """Cross-check evidence only. No motion permission or release follows."""
        with self.lock:
            robot = self._value("SELECT robot FROM jobs WHERE oid=? AND status='pending'", oid)
            if not robot:
                return False
            held = set(self.db.execute('SELECT kind,name FROM claims WHERE robot=?', (robot,)))
            try:
                return set(map(tuple, resources)) == held and bool(held)
            except TypeError:
                return False

    def hold(self, robot):
        with self.lock, self.db:
            self.inbox.active.pop(robot, None)
            self.db.execute("UPDATE jobs SET status='unknown' WHERE robot=? AND status='pending'", (robot,))

    @staticmethod
    def _matches(task, after, op, sid, item):
        slot = (sid - 1) % 4 + 1
        if (task.get('action') != op or type(task.get('slot')) is not int or task['slot'] != slot or
                type(task.get('slot_id')) is not int or task['slot_id'] != sid or task.get('item') != item or
                task.get('shelf') != 'N%02d' % ((sid - 1) // 4 + 1) or task.get('reason', True) is not None or
                task.get('carrying', False) != (item if op == 'load' else None)):
            return False
        for number, cell in enumerate(after['slots'], 1):
            if (not isinstance(cell, dict) or type(cell.get('slot')) is not int or cell['slot'] != number or
                    type(cell.get('slot_id')) is not int or cell['slot_id'] != sid - slot + number):
                return False
        target = after['slots'][slot - 1]
        expected = ('empty', None, 'empty') if op == 'load' else ('occupied', item, item)
        return tuple(target.get(k, False) for k in ('state', 'product_type', 'item')) == expected

    def apply_report(self, order_id):
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            job = self.db.execute("SELECT request,robot,session,op,slot,product FROM jobs "
                                  "WHERE oid=? AND status='pending'", (order_id,)).fetchone()
            if not job:
                return False
            request, robot, session, op, sid, item = job
            pair = self.inbox.pair(robot, session, order_id)
            if not pair or not self._matches(*pair, op, sid, item):
                return False
            if op == 'load':
                if self.item(sid) != item or self.cargo(robot):
                    return False
                self.db.execute('INSERT INTO cargo VALUES (?,?,?,?)', (robot, request, session, item))
            else:
                if self.item(sid) != 'empty' or not self.db.execute(
                        'DELETE FROM cargo WHERE robot=? AND request=? AND session=? AND item=?',
                        (robot, request, session, item)).rowcount:
                    return False
            self.db.execute('UPDATE slots SET item=? WHERE sid=?', ('empty' if op == 'load' else item, sid))
            self.db.execute("UPDATE jobs SET status='done' WHERE oid=?", (order_id,))
            # No implicit occupancy release. Operator reconciliation is outside this mock.
            return True
