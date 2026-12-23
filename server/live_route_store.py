"""Durable whole-leg use of the existing allocation and MQTT outbox journal.

The field v3 map has waiting nodes at the spurs. Hold a complete leg until
its correlated task, rear-clear event and stopped state are confirmed.
"""
from contextlib import closing
import hashlib
import json
import logging

from server.allocation_store import AllocationStore, AllocationConflict
from server.field_map_planner import validate_field_route
from server.field_robot_contract import validate_field_robot_order
from server.route_occurrence import plan_occurrence_segment, plan_patch_segment, occurrence_clearance


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(',', ':'))


class LiveRouteStore(AllocationStore):
    def __init__(self, path, map_data, *, operation_logs=None):
        super().__init__(path)
        self.operation_logs = operation_logs
        self._moving_order = {}
        self.map = map_data
        self.map_ref = '{}@v{}'.format(map_data['map_id'], map_data['version'])
        self.fingerprint = hashlib.sha256(_json(map_data).encode('ascii')).hexdigest()
        # This journal deliberately uses the original whole-leg field map.
        self.initialize()

    def _log_outcome(self, db, order_id, *, failed=False):
        if self.operation_logs is None:
            return
        # A projection error must neither undo a verified route transition nor
        # leave a partial set of movement and action messages in the journal.
        db.execute('SAVEPOINT live_log')
        try:
            self.operation_logs.record(db, order_id, failed=failed)
        except Exception:
            db.execute('ROLLBACK TO live_log')
            logging.getLogger(__name__).exception('Could not project operation log for %s', order_id)
        db.execute('RELEASE live_log')

    def initialize(self):
        super().initialize()
        with self._write() as db:
            mode = db.execute("SELECT value FROM allocation_meta WHERE key='live_route_mode'").fetchone()
            if mode is None:
                if db.execute('SELECT 1 FROM tasks LIMIT 1').fetchone():
                    raise AllocationConflict('live routes require their own persistent allocation database')
                db.execute("INSERT INTO allocation_meta VALUES ('live_route_mode','v1')")
            elif mode != ('v1',):
                raise AllocationConflict('unsupported live route journal')
            active_map = db.execute("SELECT value FROM allocation_meta WHERE key='active_map'").fetchone()
            fingerprint = db.execute("SELECT value FROM allocation_meta WHERE key='map_fingerprint'").fetchone()
            if (active_map is not None and active_map != (self.map_ref,)
                    or fingerprint is not None and fingerprint != (self.fingerprint,)):
                raise AllocationConflict('live route map identity differs from the durable journal')
            db.execute('CREATE TABLE IF NOT EXISTS live_idle (robot TEXT PRIMARY KEY, session TEXT NOT NULL, '
                       'node TEXT NOT NULL UNIQUE, incoming TEXT NOT NULL, last_order TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS live_legs (order_id TEXT PRIMARY KEY, '
                       'job_id TEXT NOT NULL, phase TEXT NOT NULL, robot TEXT NOT NULL, session TEXT NOT NULL, '
                       'generation INTEGER NOT NULL, route TEXT NOT NULL, resources TEXT NOT NULL, '
                       'incoming TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS live_inbox (robot TEXT NOT NULL, session TEXT NOT NULL, '
                       'event_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, '
                       'PRIMARY KEY(robot,session,event_id))')
            db.execute('CREATE TRIGGER IF NOT EXISTS live_idle_conflict BEFORE INSERT ON allocation_occupancy '
                       "WHEN NEW.kind='node' AND EXISTS (SELECT 1 FROM live_idle i JOIN allocation_jobs j "
                       'ON j.task_id=NEW.task_id WHERE i.node=NEW.resource_id AND i.robot!=j.robot_id) '
                       "BEGIN SELECT RAISE(ABORT,'live parked robot owns this node'); END")
            # A restarted process never revives previously prepared/attempted movement.
            interrupted = db.execute("SELECT order_id FROM live_legs WHERE state NOT IN ('finished','blocked')").fetchall()
            db.execute("UPDATE live_legs SET state='blocked' WHERE state NOT IN ('finished','blocked')")
            for (order_id,) in interrupted:
                self._log_outcome(db, order_id)
            if db.execute('SELECT 1 FROM allocation_jobs j LEFT JOIN live_legs l ON l.order_id=j.task_id '
                          'WHERE l.order_id IS NULL LIMIT 1').fetchone():
                raise AllocationConflict('unpaired allocation requires physical reconciliation')

    def park(self, robot, session, node, incoming, last_order=None):
        with self._write() as db:
            row = db.execute('SELECT session,node,incoming,last_order FROM live_idle WHERE robot=?', (robot,)).fetchone()
            expected = (session, node, incoming, last_order)
            if row == expected:
                return True
            if row is not None:
                return False
            if db.execute("SELECT 1 FROM live_legs WHERE robot=? AND state!='finished'", (robot,)).fetchone():
                return False
            if db.execute("SELECT 1 FROM allocation_occupancy WHERE kind='node' AND resource_id=?", (node,)).fetchone():
                return False
            try:
                db.execute('INSERT INTO live_idle VALUES (?,?,?,?,?)', (robot, *expected))
            except Exception as error:
                raise AllocationConflict('idle position conflicts') from error
            return True

    def idle(self):
        with closing(self._connect()) as db:
            rows = db.execute('SELECT robot,session,node,incoming,last_order FROM live_idle').fetchall()
        return {r[0]: dict(session=r[1], node=r[2], incoming=r[3], last_order=r[4]) for r in rows}

    def blocked_resources(self, robot):
        occupied = {key for key, owner in self.list_occupancy().items() if owner != robot}
        occupied.update(('node', row['node']) for owner, row in self.idle().items() if owner != robot)
        return occupied

    def prepare(self, job_id, phase, robot, session, generation, route, action, order_id, now):
        nodes = list(route.nodes)
        if len(nodes) < 2 or len(set(nodes)) != len(nodes):
            raise AllocationConflict('physical whole-leg route must be simple and nonempty')
        try:
            if route.map_ref != self.map_ref:
                raise ValueError('route uses another map')
            validate_field_route(self.map, map_ref=self.map_ref, incoming_edge=route.incoming_edge,
                                 nodes=route.nodes, edge_ids=route.edge_ids)
        except ValueError as exc:
            raise AllocationConflict('physical route direction evidence is inconsistent') from exc
        if phase == 'move':
            if action != {'type': 'none'}:
                raise AllocationConflict('patch transit cannot carry a shelf action')
            try:
                segment = plan_patch_segment(self.map, nodes)
            except ValueError as exc:
                raise AllocationConflict('invalid mainline release or spur exit') from exc
        else:
            segment = plan_occurrence_segment(self.map, nodes, 0)
        if segment.released_until != nodes[-1]:
            raise AllocationConflict('live route requires one complete reserved leg')
        order = dict(order_id=order_id, seq=1, map_id=self.map_ref, nodes=nodes,
                     released_until=nodes[-1], action_at_end=action)
        validate_field_robot_order(order)
        with self._write() as db:
            parked = db.execute('SELECT session,node,incoming FROM live_idle WHERE robot=?', (robot,)).fetchone()
            if parked != (session, nodes[0], route.incoming_edge):
                raise AllocationConflict('live route does not originate at confirmed idle position')
            if db.execute("SELECT 1 FROM live_legs WHERE robot=? AND state!='finished'", (robot,)).fetchone():
                raise AllocationConflict('robot already owns an unfinished route')
            db.execute('INSERT INTO live_legs VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (order_id, job_id, phase, robot, session, generation, _json(order),
                        _json(segment.resources), route.edge_ids[-1], 'prepared', now))
        try:
            self.create_task(order_id)
            self.allocate(order_id, robot, self.map_ref, nodes, nodes[-1], segment.resources,
                          action, map_fingerprint=self.fingerprint)
        except AllocationConflict:
            if self.get_allocation(order_id) is None:
                with self._write() as db:
                    db.execute("DELETE FROM tasks WHERE task_id=? AND status='PENDING'", (order_id,))
                    db.execute("DELETE FROM live_legs WHERE order_id=? AND state='prepared'", (order_id,))
            raise
        return order

    def leg(self, order_id):
        with closing(self._connect()) as db:
            row = db.execute('SELECT job_id,phase,robot,session,generation,route,resources,incoming,state,created '
                             'FROM live_legs WHERE order_id=?', (order_id,)).fetchone()
        if row is None:
            return None
        keys = ('job_id', 'phase', 'robot', 'session', 'generation', 'order', 'resources',
                'incoming', 'state', 'created')
        data = dict(zip(keys, row))
        data['order_id'] = order_id
        data['order'] = json.loads(data['order'])
        data['resources'] = tuple(tuple(x) for x in json.loads(data['resources']))
        return data

    def active(self):
        with closing(self._connect()) as db:
            ids = [r[0] for r in db.execute("SELECT order_id FROM live_legs WHERE state!='finished'")]
        return [self.leg(order_id) for order_id in ids]

    def finished_reposition(self, job_id, *, robot=None, session=None, generation=None):
        with closing(self._connect()) as db:
            query = "SELECT 1 FROM live_legs WHERE job_id=? AND phase='reposition' AND state='finished'"
            parameters = (job_id,)
            binding = (robot, session, generation)
            if binding != (None, None, None):
                if any(value is None for value in binding):
                    raise ValueError('reposition evidence needs robot, session and generation')
                query += ' AND robot=? AND session=? AND generation=?'
                parameters += binding
            return db.execute(query, parameters).fetchone() is not None

    def attempt(self, order_id):
        leg = self.leg(order_id)
        record = self.get_order(order_id)
        if not leg or leg['state'] != 'prepared' or not record or record['state'] != 'pending':
            raise AllocationConflict('live route is not ready for publication')
        allocation = self._bound_allocation(leg, record)
        self.mark_attempted(order_id, record['payload'], allocation, leg['resources'])
        with self._write() as db:
            db.execute("UPDATE live_legs SET state='uncertain' WHERE order_id=? AND state='prepared'", (order_id,))

    def acknowledged(self, order_id):
        leg = self.leg(order_id)
        if not leg or leg['state'] != 'uncertain':
            raise AllocationConflict('live route has no publication attempt')
        record = self.get_order(order_id)
        allocation = self._bound_allocation(leg, record)
        self.mark_broker_acked(order_id, record['payload'], allocation, leg['resources'])
        with self._write() as db:
            db.execute("UPDATE live_legs SET state='published' WHERE order_id=? AND state='uncertain'", (order_id,))

    def _bound_allocation(self, leg, record):
        allocation = self.get_allocation(leg['order_id'])
        order = leg['order']
        expected = dict(task_id=leg['order_id'], robot_id=leg['robot'], map_id=self.map_ref,
                        nodes=order['nodes'], released_until=order['released_until'],
                        map_fingerprint=self.fingerprint)
        if not record or json.loads(record['payload']) != order or allocation != expected:
            raise AllocationConflict('live route journal and allocation order disagree')
        return expected

    def block(self, order_id, *, failed=False):
        with self._write() as db:
            if db.execute("UPDATE live_legs SET state='blocked' WHERE order_id=? AND state NOT IN ('finished','blocked')",
                          (order_id,)).rowcount:
                self._log_outcome(db, order_id, failed=failed)

    def cancel_pending(self, order_id):
        """Release an allocation only when no publication attempt was recorded."""
        with self._write() as db:
            row = db.execute('SELECT l.state,o.state FROM live_legs l JOIN allocation_outbox o '
                             'ON l.order_id=o.task_id WHERE l.order_id=?', (order_id,)).fetchone()
            if row != ('prepared', 'pending'):
                raise AllocationConflict('only an unattempted physical allocation can be cancelled')
            db.execute('DELETE FROM allocation_occupancy WHERE task_id=?', (order_id,))
            db.execute('DELETE FROM allocation_outbox WHERE task_id=?', (order_id,))
            db.execute('DELETE FROM allocation_jobs WHERE task_id=?', (order_id,))
            db.execute('DELETE FROM tasks WHERE task_id=?', (order_id,))
            db.execute('DELETE FROM live_legs WHERE order_id=?', (order_id,))

    def record_evidence(self, robot, kind, payload):
        session, event = payload['robot_session'], payload['event_id']
        body = _json(payload)
        with self._write() as db:
            previous = db.execute('SELECT kind,payload FROM live_inbox WHERE robot=? AND session=? AND event_id=?',
                                  (robot, session, event)).fetchone()
            if previous is not None:
                if previous != (kind, body):
                    raise AllocationConflict('physical event identity was reused with different data')
                return False
            db.execute('INSERT INTO live_inbox VALUES (?,?,?,?,?)', (robot, session, event, kind, body))
            return True

    def evidence(self, leg, kind):
        with closing(self._connect()) as db:
            rows = db.execute('SELECT payload FROM live_inbox WHERE robot=? AND session=? AND kind=?',
                              (leg['robot'], leg['session'], kind)).fetchall()
        return [p for row in rows if (p := json.loads(row[0])).get('order_id') == leg['order_id']]

    def note_movement(self, leg, state):
        """Log one fresh, correlated progress report, never an inferred arrival.

        LiveRuntime checks connection generation and sample freshness. A
        publication, in-place pivot or unchanging starting pose is not travel.
        """
        if not self.operation_logs or leg['phase'] != 'move' or leg['state'] != 'published':
            return
        order_id, robot = leg['order_id'], leg['robot']
        if self._moving_order.get(robot) == order_id:
            return
        nodes = leg['order']['nodes']
        last, nxt, progress = state.get('last_node'), state.get('next_node'), state.get('progress')
        if (state.get('status') != 'MOVING' or state.get('order_id') != order_id
                or state.get('robot_session') != leg['session'] or state.get('map_id') != self.map_ref
                or state.get('robot_id', robot) != robot or state.get('released_until') != nodes[-1]
                or type(state.get('seq')) is not int or state['seq'] != 1
                or any(state.get(k) is not None for k in ('error', 'rejected', 'task', 'carrying'))
                or state.get('edge') != [last, nxt] or (last, nxt) not in zip(nodes, nodes[1:])
                or type(progress) not in (float, int) or not 0 <= progress <= 1
                or (last == nodes[0] and progress == 0)):
            return
        try:
            with self._write() as db:
                current = db.execute('SELECT state,phase,robot,session,generation,route FROM live_legs '
                                     'WHERE order_id=?', (order_id,)).fetchone()
                if current != ('published', 'move', robot, leg['session'], leg['generation'], _json(leg['order'])):
                    return
                self.operation_logs.record_movement(db, order_id, robot, nodes[-1])
            self._moving_order[robot] = order_id
        except Exception:
            logging.getLogger(__name__).exception('Could not project movement for %s', order_id)

    def valid_clearance(self, leg, event):
        order = leg['order']
        try:
            resources = [tuple(x) for x in event['cleared_resources']]
            if leg['phase'] == 'move':
                segment = plan_patch_segment(self.map, order['nodes'])
                if (order['action_at_end'] != {'type': 'none'} or segment.resources != leg['resources']
                        or segment.released_until != order['released_until']):
                    return False
                expected = set(segment.resources) - {('node', segment.released_until)}
            else:
                expected = occurrence_clearance(self.map, order['nodes'], 0)
            return (event.get('type') == 'rear_clear' and event.get('robot_session') == leg['session']
                    and event.get('order_id') == leg['order_id'] and event.get('map_id') == self.map_ref
                    and type(event.get('seq')) is int and event['seq'] == 1
                    and event.get('stopped_at') == order['released_until']
                    and len(resources) == len(set(resources)) == len(expected) and set(resources) == set(expected))
        except (ValueError, KeyError, TypeError):
            return False

    def verify_completion(self, order_id, event, state, result):
        leg = self.leg(order_id)
        if not leg or leg['state'] != 'published':
            raise AllocationConflict('unfinished or uncertain live order cannot release occupancy')
        order = leg['order']
        action = order['action_at_end']
        expected = action['product_type'] if action['type'] == 'pick' else None
        if leg['phase'] == 'move':
            pose = state.get('pose')
            destination = next((n for n in self.map['nodes'] if n['id'] == order['released_until']), None)
            if (destination is None or not {'task', 'carrying', 'edge', 'next_node', 'error', 'rejected'} <= state.keys()
                    or state.get('robot_id', leg['robot']) != leg['robot'] or state.get('rejected') is not None
                    or state.get('progress') is not None
                    or pose is not None and (not isinstance(pose, dict) or pose.get('src') != 'node'
                                             or [pose.get('x'), pose.get('y')] != destination['pos'])):
                raise AllocationConflict('inconsistent stopped patch report')
        if action['type'] == 'none':
            shelf_action_matches = result is None
        else:
            shelf_action_matches = (isinstance(result, dict) and result.get('result') == 'done'
                                    and result.get('robot_session') == leg['session'] and result.get('order_id') == order_id
                                    and result.get('map_id') == self.map_ref and result.get('carrying') == expected
                                    and (result.get('action') == 'observe' and result.get('shelf') == action.get('shelf')
                                         if action['type'] == 'observe' else
                                         result.get('action') == ('load' if action['type'] == 'pick' else 'unload')
                                         and result.get('slot_id') == action['slot_id']
                                         and result.get('item') == action['product_type']))
        if (not self.valid_clearance(leg, event) or state.get('robot_session') != leg['session']
                or state.get('map_id') != self.map_ref or state.get('order_id') != order_id
                or state.get('last_node') != order['released_until'] or state.get('released_until') != order['released_until']
                or type(state.get('seq')) is not int or state['seq'] != 1 or state.get('status') != 'IDLE' or state.get('error')
                or state.get('edge') is not None or state.get('next_node') is not None or state.get('task') is not None
                or state.get('carrying') != expected or not shelf_action_matches):
            raise AllocationConflict('physical completion evidence differs from the reserved route')
        with closing(self._connect()) as db:
            outbox = db.execute('SELECT state,payload FROM allocation_outbox WHERE task_id=?', (order_id,)).fetchone()
            actual = set(db.execute('SELECT kind,resource_id FROM allocation_occupancy WHERE task_id=?',
                                    (order_id,)).fetchall())
        if outbox is None or outbox[0] != 'acked' or json.loads(outbox[1]) != leg['order'] or actual != set(leg['resources']):
            raise AllocationConflict('live order and reserved route disagree')
        return leg

    def finish(self, order_id, event, state, result):
        leg = self.verify_completion(order_id, event, state, result)
        with self._write() as db:
            outbox = db.execute('SELECT state,payload FROM allocation_outbox WHERE task_id=?', (order_id,)).fetchone()
            actual = set(db.execute('SELECT kind,resource_id FROM allocation_occupancy WHERE task_id=?',
                                    (order_id,)).fetchall())
            current = db.execute('SELECT state,route,resources,robot,session,generation,incoming,phase FROM live_legs '
                                 'WHERE order_id=?', (order_id,)).fetchone()
            if (outbox is None or outbox[0] != 'acked' or json.loads(outbox[1]) != leg['order']
                    or actual != set(leg['resources']) or current is None or current[0] != 'published'
                    or json.loads(current[1]) != leg['order'] or _json(leg['resources']) != current[2]
                    or current[3:] != (leg['robot'], leg['session'], leg['generation'], leg['incoming'], leg['phase'])
                    or db.execute('SELECT status FROM tasks WHERE task_id=?', (order_id,)).fetchone() != ('ASSIGNED',)):
                raise AllocationConflict('live order and reserved route disagree')
            end = leg['order']['released_until']
            # The durable parked node takes over the full route's final node.
            updated = db.execute('UPDATE live_idle SET node=?,incoming=?,last_order=? '
                                 'WHERE robot=? AND session=? AND node=?',
                                 (end, leg['incoming'], order_id, leg['robot'], leg['session'],
                                  leg['order']['nodes'][0]))
            if updated.rowcount != 1:
                raise AllocationConflict('live idle ownership changed')
            db.execute('DELETE FROM allocation_occupancy WHERE task_id=?', (order_id,))
            db.execute('DELETE FROM allocation_outbox WHERE task_id=?', (order_id,))
            db.execute('DELETE FROM allocation_jobs WHERE task_id=?', (order_id,))
            db.execute("UPDATE tasks SET status='DONE' WHERE task_id=?", (order_id,))
            if db.execute("UPDATE live_legs SET state='finished' WHERE order_id=? AND state='published'",
                          (order_id,)).rowcount != 1:
                raise AllocationConflict('live leg changed during completion')
            self._log_outcome(db, order_id)
