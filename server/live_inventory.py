"""Durable physical shelf observations and slot claims.

Camera reports describe what was observed. They never release an active claim or
confirm a robot action. Only the correlated task result can commit that action.
"""

from contextlib import closing, contextmanager
import hashlib
import json
import math
import os
import sqlite3
import time
import uuid

from server.team_shelf_order_slots import PRODUCT_MARKERS, PRODUCT_SHELVES, slot_layout


LAYOUT = {row['slot_id']: row for row in slot_layout()}
SHELVES = frozenset(row['shelf_id'] for row in LAYOUT.values())
SHIPPING_SLOTS = {'milk': 21, 'tissue': 22, 'egg': 23, 'juice': 24}
ACTIVE = ('reserved', 'picking', 'carried', 'placing', 'unknown')


class PlanConflict(RuntimeError):
    """Recount would replace a newer balance or an outstanding movement."""


def _identity(value, name):
    if (not isinstance(value, str) or not value or len(value) > 128
            or value != value.strip() or any(ord(c) < 32 for c in value)
            or any(c in value for c in ('/', '+', '#'))):
        raise ValueError('invalid ' + name)
    return value


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _canonical(value):
    try:
        data = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                          allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError('invalid JSON observation') from exc
    if len(data) > 64 * 1024:
        raise ValueError('observation exceeds size limit')
    return data.decode('utf-8'), hashlib.sha256(data).hexdigest()


def _slots(shelf, rows, *, robot=False):
    if shelf not in SHELVES or not isinstance(rows, list) or len(rows) != 4:
        raise ValueError('all four slots of a known shelf are required')
    parsed = {}
    expected = {slot for slot, layout in LAYOUT.items() if layout['shelf_id'] == shelf}
    for row in rows:
        required = {'slot_id', 'state', 'product_type'}
        allowed = required | {'marker_id'}
        if robot:
            allowed |= {'slot', 'item'}
        if (not isinstance(row, dict) or not required.issubset(row) or set(row) - allowed
                or (not robot and 'marker_id' not in row)):
            raise ValueError('invalid slot fields')
        slot, state, product = row['slot_id'], row['state'], row['product_type']
        marker = row.get('marker_id')
        if (type(slot) is not int or slot not in expected or slot in parsed
                or state not in ('occupied', 'empty', 'unknown')):
            raise ValueError('invalid or duplicate shelf slot')
        if state == 'occupied':
            if (not isinstance(product, str) or product not in PRODUCT_MARKERS
                    or type(marker) is not int or marker != PRODUCT_MARKERS[product]):
                raise ValueError('product marker differs from claimed product')
        elif product is not None or marker is not None:
            raise ValueError('empty or unknown slots cannot carry product evidence')
        if robot and ('slot' in row and (type(row['slot']) is not int
                                        or row['slot'] != LAYOUT[slot]['slot_index'] + 1)
                      or 'item' in row and row['item'] != (product if state == 'occupied' else state)):
            raise ValueError('robot slot aliases differ')
        parsed[slot] = (state, product, marker)
    return parsed


class LiveInventory:
    """Physical inventory journal, bound to explicit camera and robot evidence.

    The application must own a single instance per database and authenticate each
    MQTT device through its broker/ACL. The camera allowlist validates the
    application identity and shelf binding; it does not authenticate MQTT users.
    """

    def __init__(self, path, camera_shelves, *, clock=time.time, max_age_seconds=5.0,
                 task_max_age_seconds=30.0, map_id='mat_ssafy_v3@v0'):
        self.path = os.fspath(path)
        if not isinstance(self.path, str) or not self.path or self.path == ':memory:':
            raise ValueError('physical inventory requires a file-backed database')
        if (not isinstance(camera_shelves, dict) or not callable(clock)
                or not _number(max_age_seconds) or not 0 < max_age_seconds <= 60
                or not _number(task_max_age_seconds) or not 0 < task_max_age_seconds <= 120):
            raise ValueError('invalid physical inventory configuration')
        self.camera_shelves = {}
        for camera, shelves in camera_shelves.items():
            _identity(camera, 'camera ID')
            if isinstance(shelves, str):
                shelves = (shelves,)
            if (not isinstance(shelves, (tuple, list, set, frozenset)) or not shelves
                    or any(not isinstance(shelf, str) or shelf not in SHELVES for shelf in shelves)):
                raise ValueError('invalid camera shelf allowlist')
            self.camera_shelves[camera] = frozenset(shelves)
        self.clock = clock
        self.max_age = float(max_age_seconds)
        self.task_max_age = float(task_max_age_seconds)
        self.map_id = _identity(map_id, 'map ID')
        self._initialize()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
                db.execute('COMMIT')
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise

    def _initialize(self):
        with self._write() as db:
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_meta ('
                       'singleton INTEGER PRIMARY KEY CHECK(singleton=1), map_id TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO live_inventory_meta VALUES(1,?)', (self.map_id,))
            if db.execute('SELECT map_id FROM live_inventory_meta WHERE singleton=1').fetchone()[0] != self.map_id:
                raise ValueError('physical inventory map identity differs')
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_slots ('
                       'slot_id INTEGER PRIMARY KEY, state TEXT NOT NULL, product_type TEXT, marker_id INTEGER, '
                       'observed_at REAL, observer TEXT, fresh INTEGER NOT NULL DEFAULT 0)')
            db.executemany("INSERT OR IGNORE INTO live_inventory_slots(slot_id,state) VALUES(?,'unknown')",
                           [(slot,) for slot in LAYOUT])
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_frames ('
                       'observer TEXT NOT NULL, capture_id TEXT NOT NULL, shelf_id TEXT NOT NULL, '
                       'captured_at REAL NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL, '
                       'PRIMARY KEY(observer,capture_id))')
            db.execute('CREATE INDEX IF NOT EXISTS live_frames_observer_shelf '
                       'ON live_inventory_frames(observer,shelf_id,captured_at)')
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_jobs ('
                       'job_id TEXT PRIMARY KEY, kind TEXT NOT NULL, product_type TEXT NOT NULL, '
                       'source_slot_id INTEGER NOT NULL REFERENCES live_inventory_slots(slot_id), '
                       'destination_slot_id INTEGER NOT NULL REFERENCES live_inventory_slots(slot_id), '
                       'state TEXT NOT NULL, created_at REAL NOT NULL, robot_id TEXT, robot_session TEXT, '
                       'pickup_order_id TEXT UNIQUE, delivery_order_id TEXT UNIQUE, reason TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_claims ('
                       'slot_id INTEGER PRIMARY KEY REFERENCES live_inventory_slots(slot_id), '
                       'job_id TEXT NOT NULL REFERENCES live_inventory_jobs(job_id))')
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_results ('
                       'robot_id TEXT NOT NULL, event_id TEXT NOT NULL, job_id TEXT NOT NULL '
                       'REFERENCES live_inventory_jobs(job_id), digest TEXT NOT NULL, payload TEXT NOT NULL, '
                       'PRIMARY KEY(robot_id,event_id))')
            db.execute('CREATE TABLE IF NOT EXISTS live_inventory_plan ('
                       'singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS live_practice_samples ('
                       'second INTEGER PRIMARY KEY, captured_at REAL NOT NULL, counts TEXT NOT NULL)')
            self._validate_claims(db)
            # A new server process requires a new observation. Old observations
            # and all claims remain available to the operator for diagnosis.
            db.execute('UPDATE live_inventory_slots SET fresh=0')
            db.execute("UPDATE live_inventory_jobs SET state='unknown',reason='server restarted during physical work' "
                       "WHERE state IN ('picking','carried','placing')")

    @staticmethod
    def _validate_claims(db):
        expected = set()
        known_states = set(ACTIVE) | {'completed', 'cancelled'}
        for job in db.execute('SELECT job_id,kind,product_type,source_slot_id,destination_slot_id,state '
                              'FROM live_inventory_jobs'):
            product = job['product_type']
            source = LAYOUT.get(job['source_slot_id'])
            destination = LAYOUT.get(job['destination_slot_id'])
            if (product not in PRODUCT_SHELVES or source is None or destination is None
                    or job['state'] not in known_states
                    or (job['kind'] == 'replenishment' and
                        (source['shelf_id'] != 'N01' or destination['shelf_id'] != PRODUCT_SHELVES[product]))
                    or (job['kind'] == 'shipment' and
                        (source['shelf_id'] != PRODUCT_SHELVES[product]
                         or destination['slot_id'] != SHIPPING_SLOTS[product]))
                    or job['kind'] not in ('replenishment', 'shipment')):
                raise ValueError('physical inventory job history is inconsistent')
            if job['state'] in ACTIVE:
                expected |= {(source['slot_id'], job['job_id']), (destination['slot_id'], job['job_id'])}
        actual = {tuple(row) for row in db.execute('SELECT slot_id,job_id FROM live_inventory_claims')}
        if expected != actual or db.execute('PRAGMA foreign_key_check(live_inventory_claims)').fetchone() is not None:
            raise ValueError('physical inventory claims differ from active jobs')

    def _now(self):
        now = self.clock()
        if not _number(now) or now <= 0:
            raise ValueError('physical inventory clock unavailable')
        return float(now)

    @staticmethod
    def _check_time(stamp, now, max_age):
        if not _number(stamp) or stamp <= 0 or not -1 <= now - stamp <= max_age:
            raise ValueError('observation is stale or has an invalid timestamp')

    def _apply_frame(self, db, observer, capture, shelf, stamp, parsed, data, *, now, max_age):
        encoded, digest = _canonical(data)
        existing = db.execute('SELECT digest FROM live_inventory_frames WHERE observer=? AND capture_id=?',
                              (observer, capture)).fetchone()
        if existing is not None:
            if existing[0] != digest:
                raise ValueError('capture ID reused with different content')
            return {'status': 'duplicate', 'shelf_id': shelf}
        self._check_time(stamp, now, max_age)
        previous = db.execute('SELECT MAX(captured_at) FROM live_inventory_frames WHERE observer=? AND shelf_id=?',
                              (observer, shelf)).fetchone()[0]
        if previous is not None and stamp <= previous:
            raise ValueError('capture timestamp is not newer for this shelf and observer')
        db.execute('INSERT INTO live_inventory_frames VALUES(?,?,?,?,?,?)',
                   (observer, capture, shelf, stamp, digest, encoded))
        for slot, (state, product, marker) in parsed.items():
            current = db.execute('SELECT state,product_type,marker_id,observed_at FROM live_inventory_slots '
                                 'WHERE slot_id=?', (slot,)).fetchone()
            if current['observed_at'] == stamp and tuple(current)[:3] != (state, product, marker):
                # Different cameras or robots may report conflicting states at
                # the same timestamp. Do not pick an arbitrary winner.
                db.execute("UPDATE live_inventory_slots SET state='unknown',product_type=NULL,marker_id=NULL,"
                           'fresh=0 WHERE slot_id=?', (slot,))
                continue
            # Delayed reports from a different device must not undo a newer
            # camera observation or task result. Unknown stays unknown.
            db.execute('UPDATE live_inventory_slots SET state=?,product_type=?,marker_id=?,observed_at=?,'
                       'observer=?,fresh=? WHERE slot_id=? AND (observed_at IS NULL OR observed_at < ?)',
                       (state, product, marker, stamp, observer, int(now - stamp <= self.max_age), slot, stamp))
        return {'status': 'accepted', 'shelf_id': shelf}

    def ingest(self, topic, payload, *, qos=1, retained=False):
        """Accept one identified four-slot camera capture from the configured shelf."""
        required = {'camera_id', 'capture_id', 'captured_at', 'shelf_id', 'slots'}
        optional = {'product_id', 'detected_count', 'shortage_count', 'confidence'}
        if (type(qos) is not int or qos != 1 or retained is not False or not isinstance(payload, dict)
                or not required.issubset(payload) or set(payload) - required - optional):
            raise ValueError('invalid physical camera envelope')
        camera = _identity(payload['camera_id'], 'camera ID')
        capture = _identity(payload['capture_id'], 'capture ID')
        shelf = payload['shelf_id']
        if (not isinstance(shelf, str) or shelf not in self.camera_shelves.get(camera, ())
                or topic != 'vision/shelf/' + shelf):
            raise ValueError('camera is not allowed to observe this shelf')
        parsed = _slots(shelf, payload['slots'])
        if optional & set(payload):
            if (not optional.issubset(payload) or not isinstance(payload['product_id'], str)
                    or payload['product_id'] not in PRODUCT_SHELVES
                    or PRODUCT_SHELVES[payload['product_id']] != shelf
                    or any(type(payload[key]) is not int or not 0 <= payload[key] <= 4
                           for key in ('detected_count', 'shortage_count'))
                    or not _number(payload['confidence']) or not 0 <= payload['confidence'] <= 1):
                raise ValueError('invalid optional stock summary')
            product = payload['product_id']
            if (payload['detected_count'] != sum(state == 'occupied' and name == product
                                                for state, name, _ in parsed.values())
                    or payload['shortage_count'] != sum(state == 'empty' for state, _, _ in parsed.values())):
                raise ValueError('stock summary differs from classified slots')
        with self._write() as db:
            return self._apply_frame(db, 'camera:' + camera, capture, shelf, payload['captured_at'],
                                     parsed, payload, now=self._now(), max_age=self.max_age)

    @staticmethod
    def _robot_slots(shelf, body):
        if (not isinstance(body, dict) or body.get('shelf') != shelf
                or type(body.get('seen')) is not bool or 'wrong_shelf' not in body
                or body['wrong_shelf'] is not None):
            raise ValueError('robot did not identify the expected shelf')
        if not body['seen']:
            return {slot: ('unknown', None, None) for slot, layout in LAYOUT.items()
                    if layout['shelf_id'] == shelf}
        return _slots(shelf, body.get('slots'), robot=True)

    def record_shelf_observation(self, robot_id, payload, *, robot_session, map_id,
                                 qos=1, retained=False):
        """Accept an authorized robot shelf report after the caller binds its live order.

        This is observational and never commits task effects or releases claims.
        """
        _identity(robot_id, 'robot ID')
        if (not isinstance(payload, dict) or payload.get('type') != 'shelf_state'
                or payload.get('robot_session') != robot_session or map_id != self.map_id
                or payload.get('map_id') != map_id or payload.get('phase') not in ('before', 'after')
                or type(qos) is not int or qos != 1 or retained is not False):
            raise ValueError('robot shelf report differs from its authorized envelope')
        _identity(robot_session, 'robot session')
        capture = _identity(payload.get('event_id'), 'event ID')
        _identity(payload.get('order_id'), 'order ID')
        shelf = payload.get('shelf')
        if not isinstance(shelf, str) or shelf not in SHELVES:
            raise ValueError('unknown physical shelf')
        parsed = self._robot_slots(shelf, payload)
        with self._write() as db:
            return self._apply_frame(db, 'robot:' + robot_id + ':' + robot_session, capture, shelf,
                                     payload.get('ts'), parsed, payload, now=self._now(),
                                     max_age=self.task_max_age)

    def _fresh(self, row, now):
        return (bool(row['fresh']) and row['observed_at'] is not None
                and -1 <= now - row['observed_at'] <= self.max_age)

    @staticmethod
    def _job(db, job_id):
        row = db.execute('SELECT * FROM live_inventory_jobs WHERE job_id=?', (job_id,)).fetchone()
        if row is None:
            raise ValueError('unknown physical inventory job')
        job = dict(row)
        for prefix in ('source', 'destination'):
            layout = LAYOUT[job[prefix + '_slot_id']]
            job[prefix + '_shelf'] = layout['shelf_id']
            job[prefix + '_node'] = layout['stop_node']
        return job

    @staticmethod
    def _slot_rows(db):
        return list(db.execute('SELECT s.*,c.job_id AS claim FROM live_inventory_slots s '
                               'LEFT JOIN live_inventory_claims c USING(slot_id) ORDER BY slot_id'))

    def get_job(self, job_id):
        with closing(self._connect()) as db:
            return self._job(db, job_id)

    def pending_jobs(self):
        with closing(self._connect()) as db:
            return [self._job(db, row[0]) for row in db.execute(
                "SELECT job_id FROM live_inventory_jobs WHERE state='reserved' ORDER BY created_at,job_id")]

    def invalidate_observations(self, shelf_id=None):
        """Discard one shelf's or all shelves' freshness without releasing claims."""
        if shelf_id is not None and shelf_id not in SHELVES:
            raise ValueError('unknown physical shelf')
        with self._write() as db:
            if shelf_id is None:
                db.execute('UPDATE live_inventory_slots SET fresh=0')
            else:
                db.executemany('UPDATE live_inventory_slots SET fresh=0 WHERE slot_id=?',
                               [(slot,) for slot, layout in LAYOUT.items() if layout['shelf_id'] == shelf_id])

    @staticmethod
    def _plan(db):
        row = db.execute('SELECT payload FROM live_inventory_plan WHERE singleton=1').fetchone()
        return json.loads(row[0]) if row else None

    def _save_plan(self, db, plan):
        plan['revision'] += 1
        plan['updated_at'] = self._now()
        db.execute('INSERT OR REPLACE INTO live_inventory_plan VALUES(1,?)', (_canonical(plan)[0],))
        return plan

    def configure_plan(self, *, revision, initial, targets, customer):
        """Register a physical recount without fabricating any camera observations."""
        if (type(revision) is not int or revision < 0
                or any(not isinstance(group, dict) or group.keys() != PRODUCT_SHELVES.keys()
                       for group in (initial, targets, customer))
                or any(not isinstance(lanes, list) or len(lanes) != 4
                       or any(type(n) is not int or not 0 <= n <= 99 for n in lanes)
                       for lanes in initial.values())
                or any(type(n) is not int or not 0 <= n <= 4 for n in targets.values())
                or any(type(flag) is not bool for flag in customer.values())):
            raise ValueError('invalid inventory plan')
        with self._write() as db:
            current = self._plan(db)
            if revision != (current['revision'] if current else 0):
                raise PlanConflict('inventory balance changed')
            if db.execute('SELECT 1 FROM live_inventory_claims LIMIT 1').fetchone():
                raise PlanConflict('inventory slots are claimed')
            # Editing targets must not turn the remaining balance into a new
            # starting count. Only recounted lanes receive a new baseline.
            baseline = initial
            if current:
                baseline = current['initial']
                for product, lanes in initial.items():
                    for i, count in enumerate(lanes):
                        if count != current['on_hand'][product][i]:
                            baseline[product][i] = count
            return self._save_plan(db, dict(revision=revision, initial=baseline, on_hand=initial,
                                             targets=targets, customer=customer))

    def record_practice(self, captured_at, counts):
        """Sample the unassigned marker feed without touching the 24 physical slots."""
        with self._write() as db:
            db.execute('INSERT OR IGNORE INTO live_practice_samples VALUES(?,?,?)',
                       (int(captured_at), captured_at, json.dumps(counts)))

    def snapshot(self):
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            now = self._now()
            slots = []
            for row in self._slot_rows(db):
                fresh = self._fresh(row, now)
                slots.append(dict(LAYOUT[row['slot_id']], state=row['state'] if fresh else 'unknown',
                                  product_type=row['product_type'] if fresh else None,
                                  observed_state=row['state'], observed_product_type=row['product_type'],
                                  observed_at=row['observed_at'], observer=row['observer'], fresh=fresh,
                                  claimed_by=row['claim']))
            jobs = [self._job(db, row[0]) for row in db.execute(
                'SELECT job_id FROM live_inventory_jobs ORDER BY created_at,job_id')]
            claims = [{'slot_id': row['slot_id'], 'job_id': row['claimed_by']}
                      for row in slots if row['claimed_by'] is not None]
            sample = db.execute('SELECT captured_at,counts FROM live_practice_samples '
                                'ORDER BY second DESC LIMIT 1').fetchone()
            return {'map_id': self.map_id, 'slots': slots, 'jobs': jobs, 'claims': claims,
                    'plan': self._plan(db),
                    'practice': dict(captured_at=sample[0], counts=json.loads(sample[1])) if sample else None}

    @staticmethod
    def _reserve(db, kind, product, source, destination, now):
        job_id = uuid.uuid4().hex
        db.execute('INSERT INTO live_inventory_jobs(job_id,kind,product_type,source_slot_id,destination_slot_id,'
                   'state,created_at) VALUES(?,?,?,?,?,?,?)',
                   (job_id, kind, product, source, destination, 'reserved', now))
        db.executemany('INSERT INTO live_inventory_claims VALUES(?,?)', ((source, job_id), (destination, job_id)))
        return LiveInventory._job(db, job_id)

    def _can_replenish(self, targets, product, plan, threshold, now):
        if any(not self._fresh(row, now) or row['state'] == 'unknown'
               or row['state'] == 'occupied' and row['product_type'] != product for row in targets):
            return False
        # An apparently empty face can hide a stalled queue. Do not
        # fill a shelf whose visible lanes disagree with its ledger.
        if plan and any((row['state'] == 'occupied') !=
                        (plan['on_hand'][product][LAYOUT[row['slot_id']]['slot_index']] > 0)
                        for row in targets):
            return False
        stocked = sum(row['state'] == 'occupied' or row['claim'] is not None for row in targets)
        return stocked < (plan['targets'][product] if plan else threshold)

    def reserve_transfer(self, source: int, destination: int) -> dict:
        """Reserve the exact observed pair for the normal verified pick/place lifecycle."""
        if (type(source) is not int or type(destination) is not int
                or source not in LAYOUT or destination not in LAYOUT
                or LAYOUT[source]['shelf_id'] == LAYOUT[destination]['shelf_id']):
            raise ValueError('two physical slots on different shelves are required')
        with self._write() as db:
            rows = {row['slot_id']: row for row in self._slot_rows(db)}
            if any(row['claim'] is not None for row in rows.values()):
                raise PlanConflict('physical inventory already has an active job')
            now = self._now()
            start, end = rows[source], rows[destination]
            product = start['product_type']
            if (not self._fresh(start, now) or start['state'] != 'occupied'
                    or product not in PRODUCT_MARKERS or start['marker_id'] != PRODUCT_MARKERS[product]
                    or not self._fresh(end, now) or end['state'] != 'empty'
                    or end['product_type'] is not None or end['marker_id'] is not None):
                raise PlanConflict('fresh product and empty destination observations are required')
            origin, target = LAYOUT[source]['shelf_id'], LAYOUT[destination]['shelf_id']
            plan = self._plan(db)
            if origin == PRODUCT_SHELVES[product] and destination == SHIPPING_SLOTS[product]:
                if plan and (not plan['customer'][product]
                             or plan['on_hand'][product][LAYOUT[source]['slot_index']] < 1):
                    raise PlanConflict('shipment conflicts with physical inventory plan')
                kind = 'shipment'
            elif origin == 'N01' and target == PRODUCT_SHELVES[product]:
                targets = [row for slot, row in rows.items() if LAYOUT[slot]['shelf_id'] == target]
                if not self._can_replenish(targets, product, plan, 4, now):
                    raise PlanConflict('replenishment conflicts with shelf observations or inventory plan')
                kind = 'replenishment'
            else:
                raise ValueError('selected slots do not match the product storage or shipping assignment')
            return self._reserve(db, kind, product, source, destination, now)

    def plan_replenishment(self, *, threshold=4):
        """Reserve one unclaimed source and one confirmed destination vacancy."""
        if type(threshold) is not int or not 1 <= threshold <= 4:
            raise ValueError('stock target must be 1 to 4')
        with self._write() as db:
            now = self._now()
            rows = self._slot_rows(db)
            plan = self._plan(db)
            if plan and any(row['claim'] for row in rows):
                return None
            for product, shelf in PRODUCT_SHELVES.items():
                targets = [row for row in rows if LAYOUT[row['slot_id']]['shelf_id'] == shelf]
                if not self._can_replenish(targets, product, plan, threshold, now):
                    continue
                source = next((row['slot_id'] for row in rows if LAYOUT[row['slot_id']]['shelf_id'] == 'N01'
                               and self._fresh(row, now) and row['state'] == 'occupied'
                               and row['product_type'] == product and row['claim'] is None), None)
                destination = next((row['slot_id'] for row in targets if row['state'] == 'empty'
                                    and row['claim'] is None), None)
                if source is not None and destination is not None:
                    return self._reserve(db, 'replenishment', product, source, destination, now)
            return None

    def plan_shipment(self, product_type):
        """Reserve one sale-shelf item and its fixed sorted N06 destination slot."""
        if not isinstance(product_type, str) or product_type not in PRODUCT_SHELVES:
            raise ValueError('unknown physical product')
        with self._write() as db:
            now = self._now()
            rows = self._slot_rows(db)
            target = next(row for row in rows if row['slot_id'] == SHIPPING_SLOTS[product_type])
            plan = self._plan(db)
            if plan and (not plan['customer'][product_type] or any(row['claim'] for row in rows)):
                return None
            if not self._fresh(target, now) or target['state'] != 'empty' or target['claim'] is not None:
                return None
            source = next((row['slot_id'] for row in rows if LAYOUT[row['slot_id']]['shelf_id'] == PRODUCT_SHELVES[product_type]
                           and self._fresh(row, now) and row['state'] == 'occupied'
                           and row['product_type'] == product_type and row['claim'] is None
                           and (not plan or plan['on_hand'][product_type][LAYOUT[row['slot_id']]['slot_index']] > 0)), None)
            if source is None:
                return None
            return self._reserve(db, 'shipment', product_type, source, target['slot_id'], now)

    def _check_slot(self, db, slot, job, *, state, product, require_fresh=True,
                    require_observation=False):
        row = db.execute('SELECT s.*,c.job_id AS claim FROM live_inventory_slots s '
                         'LEFT JOIN live_inventory_claims c USING(slot_id) WHERE slot_id=?', (slot,)).fetchone()
        if (row is None or row['claim'] != job['job_id'] or row['state'] != state
                or row['product_type'] != product or require_fresh and not self._fresh(row, self._now())
                or require_observation and not row['fresh']):
            raise ValueError('claimed physical slot no longer has matching fresh observation')

    def _check_pick_pair(self, db, job, allow_held_observation):
        if type(allow_held_observation) is not bool:
            raise ValueError('held-observation authorization must be explicit')
        if allow_held_observation and not 0 <= self._now() - job['created_at'] <= 120:
            raise ValueError('held physical slot reservation expired')
        self._check_slot(db, job['source_slot_id'], job, state='occupied', product=job['product_type'],
                         require_fresh=not allow_held_observation, require_observation=True)
        self._check_slot(db, job['destination_slot_id'], job, state='empty', product=None,
                         require_fresh=not allow_held_observation, require_observation=True)

    def verify_pickup_claim(self, job_id, *, allow_held_observation=False,
                            robot_id=None, robot_session=None, order_id=None):
        """Recheck an unassigned pair, or its exact bound pickup before enqueue."""
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            job = self._job(db, job_id)
            binding = (robot_id, robot_session, order_id)
            if binding == (None, None, None):
                if job['state'] != 'reserved':
                    raise ValueError('physical job is not queued')
            elif (any(value is None for value in binding) or job['state'] != 'picking'
                  or binding != (job['robot_id'], job['robot_session'], job['pickup_order_id'])):
                raise ValueError('physical pickup claim binding changed')
            self._check_pick_pair(db, job, allow_held_observation)

    def verify_fresh_destination(self, job_id):
        """Manual delivery additionally needs a current view of the claimed empty slot."""
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            job = self._job(db, job_id)
            if job['state'] not in ('carried', 'placing'):
                raise ValueError('physical pickup is not confirmed')
            self._check_slot(db, job['destination_slot_id'], job, state='empty', product=None)

    def verify_delivery_claim(self, job_id, robot_id, robot_session, order_id):
        """Recheck the exact carried item's exclusive empty destination before enqueue."""
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            job = self._job(db, job_id)
            if (job['state'] != 'placing' or (robot_id, robot_session, order_id) !=
                    (job['robot_id'], job['robot_session'], job['delivery_order_id'])):
                raise ValueError('physical delivery claim binding changed')
            self._check_slot(db, job['destination_slot_id'], job, state='empty', product=None,
                             require_fresh=False, require_observation=True)

    def claim_job(self, job_id, robot_id, robot_session, pickup_order_id, delivery_order_id,
                  *, allow_held_observation=False):
        """Bind a queued pair to one robot and persist the pickup attempt before sending."""
        if type(allow_held_observation) is not bool:
            raise ValueError('held-observation authorization must be explicit')
        for name, value in (('robot ID', robot_id), ('robot session', robot_session),
                            ('pickup order ID', pickup_order_id), ('delivery order ID', delivery_order_id)):
            _identity(value, name)
        if pickup_order_id == delivery_order_id:
            raise ValueError('pickup and delivery IDs must differ')
        with self._write() as db:
            job = self._job(db, job_id)
            if job['state'] != 'reserved':
                raise ValueError('physical job is not queued')
            if db.execute("SELECT 1 FROM live_inventory_jobs WHERE robot_id=? AND state IN "
                          "('picking','carried','placing','unknown')", (robot_id,)).fetchone():
                raise ValueError('robot already owns an active physical job')
            if db.execute('SELECT 1 FROM live_inventory_jobs WHERE pickup_order_id IN (?,?) '
                          'OR delivery_order_id IN (?,?)', (pickup_order_id, delivery_order_id,
                                                           pickup_order_id, delivery_order_id)).fetchone():
                raise ValueError('physical order ID was already used')
            # A caller that has completed a deliberate reposition may keep
            # using the bounded slot claims. Transport invalidation or a newer
            # unknown/contradictory observation still prevents the pickup. The
            # real robot checks these slots again before its physical action.
            self._check_pick_pair(db, job, allow_held_observation)
            db.execute("UPDATE live_inventory_jobs SET state='picking',robot_id=?,robot_session=?,"
                       'pickup_order_id=?,delivery_order_id=? WHERE job_id=?',
                       (robot_id, robot_session, pickup_order_id, delivery_order_id, job_id))
            return self._job(db, job_id)

    def mark_delivery_dispatched(self, job_id):
        with self._write() as db:
            job = self._job(db, job_id)
            if job['state'] != 'carried':
                raise ValueError('physical job has no confirmed pickup')
            # The pair was reserved with fresh evidence and has remained
            # exclusively claimed throughout pickup. A shelf without a fixed
            # camera may not be observed again until the robot reaches it.
            # The robot must still verify vacancy before unloading; any newer
            # conflicting observation here blocks dispatch.
            self._check_slot(db, job['destination_slot_id'], job, state='empty', product=None,
                             require_fresh=False, require_observation=True)
            db.execute("UPDATE live_inventory_jobs SET state='placing' WHERE job_id=?", (job_id,))
            return self._job(db, job_id)

    def record_task_result(self, robot_id, payload):
        """Commit a matching robot load/unload outcome once, including visual verification."""
        _identity(robot_id, 'robot ID')
        if not isinstance(payload, dict) or payload.get('type') != 'task_result':
            raise ValueError('invalid physical task result')
        event = _identity(payload.get('event_id'), 'event ID')
        order_id = _identity(payload.get('order_id'), 'order ID')
        encoded, digest = _canonical(payload)
        with self._write() as db:
            previous = db.execute('SELECT job_id,digest FROM live_inventory_results WHERE robot_id=? AND event_id=?',
                                  (robot_id, event)).fetchone()
            if previous is not None:
                if previous['digest'] != digest:
                    raise ValueError('robot event ID reused with different content')
                return self._job(db, previous['job_id'])
            row = db.execute('SELECT job_id,pickup_order_id FROM live_inventory_jobs WHERE '
                             'pickup_order_id=? OR delivery_order_id=?', (order_id, order_id)).fetchone()
            if row is None:
                raise ValueError('task result does not match a physical inventory order')
            job = self._job(db, row['job_id'])
            pick = row['pickup_order_id'] == order_id
            prefix = 'source' if pick else 'destination'
            slot = job[prefix + '_slot_id']
            shelf = job[prefix + '_shelf']
            if (job['robot_id'] != robot_id or job['robot_session'] != payload.get('robot_session')
                    or payload.get('map_id') != self.map_id or job['state'] != ('picking' if pick else 'placing')
                    or payload.get('action') != ('load' if pick else 'unload') or payload.get('shelf') != shelf
                    or type(payload.get('slot_id')) is not int or payload['slot_id'] != slot
                    or type(payload.get('slot')) is not int or payload['slot'] != LAYOUT[slot]['slot_index'] + 1
                    or payload.get('item') != job['product_type'] or payload.get('result') not in ('done', 'failed')):
                raise ValueError('task result differs from the bound robot, action or slot')
            now = self._now()
            self._check_time(payload.get('ts'), now, self.task_max_age)
            state, product, marker = (('empty', None, None) if pick else
                                      ('occupied', job['product_type'], PRODUCT_MARKERS[job['product_type']]))
            reason = None
            if (payload['result'] != 'done' or payload.get('reason') is not None
                    or payload.get('carrying') != (job['product_type'] if pick else None)):
                reason = 'physical action failed or carrying differs'
            else:
                try:
                    parsed = self._robot_slots(shelf, payload.get('shelf_state'))
                    if parsed[slot] != (state, product, marker):
                        raise ValueError('target slot after action does not match')
                except ValueError:
                    reason = 'physical action result lacks matching shelf verification'
            db.execute('INSERT INTO live_inventory_results VALUES(?,?,?,?,?)',
                       (robot_id, event, job['job_id'], digest, encoded))
            if reason is not None:
                db.execute("UPDATE live_inventory_jobs SET state='unknown',reason=? WHERE job_id=?",
                           (reason, job['job_id']))
                return self._job(db, job['job_id'])
            # Explicit robot result is stronger than a pre-action cached frame,
            # but never overwrite a more recent, contradictory observation.
            current = db.execute('SELECT * FROM live_inventory_slots WHERE slot_id=?', (slot,)).fetchone()
            newer_observation = current['observed_at'] is not None and current['observed_at'] >= payload['ts']
            # An occluded fixed camera can say only that it did not determine
            # the slot contents. A correlated, verified arm result may still
            # finish, while this newer unknown observation remains ineligible
            # for planning until the camera can see the slot again.
            camera_unknown = (newer_observation and current['state'] == 'unknown'
                              and isinstance(current['observer'], str) and current['observer'].startswith('camera:'))
            if camera_unknown:
                # A later occlusion also must not hide the most recent known
                # camera contradiction after the arm's verification timestamp.
                frames = db.execute('SELECT payload FROM live_inventory_frames WHERE observer=? AND shelf_id=? '
                                    'AND captured_at>=? ORDER BY captured_at DESC',
                                    (current['observer'], shelf, payload['ts']))
                for frame in frames:
                    prior = _slots(shelf, json.loads(frame['payload'])['slots'])[slot]
                    if prior[0] != 'unknown':
                        camera_unknown = prior == (state, product, marker)
                        break
            if (newer_observation and not camera_unknown
                    and (current['state'], current['product_type'], current['marker_id']) != (state, product, marker)):
                db.execute("UPDATE live_inventory_jobs SET state='unknown',reason=? WHERE job_id=?",
                           ('newer shelf observation contradicts task result', job['job_id']))
                return self._job(db, job['job_id'])
            # Only the storage leg changes a FIFO balance. Use the same
            # transaction as the verified result so replay cannot count twice.
            if shelf == PRODUCT_SHELVES[job['product_type']]:
                plan = self._plan(db)
                if plan:
                    lanes = plan['on_hand'][job['product_type']]
                    index = LAYOUT[slot]['slot_index']
                    if (pick and lanes[index] < 1) or (not pick and lanes[index] != 0):
                        raise ValueError('storage balance conflicts with claimed movement')
                    lanes[index] += -1 if pick else 1
                    self._save_plan(db, plan)
            stamp = payload['ts']
            if not camera_unknown:
                db.execute('UPDATE live_inventory_slots SET state=?,product_type=?,marker_id=?,observed_at=?,observer=?,'
                           'fresh=? WHERE slot_id=? AND (observed_at IS NULL OR observed_at <= ?)',
                           (state, product, marker, stamp, 'task:' + robot_id, int(now - stamp <= self.max_age), slot, stamp))
            db.execute('UPDATE live_inventory_jobs SET state=?,reason=NULL WHERE job_id=?',
                       ('carried' if pick else 'completed', job['job_id']))
            if not pick:
                db.execute('DELETE FROM live_inventory_claims WHERE job_id=?', (job['job_id'],))
            return self._job(db, job['job_id'])

    def mark_unknown(self, job_id, reason):
        if not isinstance(reason, str) or not reason or len(reason) > 512:
            raise ValueError('invalid physical outcome reason')
        with self._write() as db:
            job = self._job(db, job_id)
            if job['state'] not in ACTIVE:
                raise ValueError('terminal physical inventory job')
            db.execute("UPDATE live_inventory_jobs SET state='unknown',reason=? WHERE job_id=?", (reason, job_id))
            return self._job(db, job_id)

    def cancel_reserved(self, job_id):
        """Release an unassigned, never-published pair. Active claims require recovery."""
        with self._write() as db:
            if self._job(db, job_id)['state'] != 'reserved':
                raise ValueError('only a never-assigned job may be cancelled')
            db.execute("UPDATE live_inventory_jobs SET state='cancelled' WHERE job_id=?", (job_id,))
            db.execute('DELETE FROM live_inventory_claims WHERE job_id=?', (job_id,))
            return self._job(db, job_id)
