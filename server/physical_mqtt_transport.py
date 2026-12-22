"""One-shot transport boundary tested with a fake endpoint only.

No broker connection or retry loop. A future adapter must check its own
connection generation atomically with the write and disable client replay.
"""
import copy
import hashlib
import sqlite3

from agv.link.orders import OrderBook
from server.field_robot_contract import validate_field_robot_order
from server.order_publisher import _payload
from server.physical_task_inbox import MAP, ROBOTS


class PhysicalMqttTransport:
    def __init__(self, inbox, proof, send, *, enabled=False):
        self.inbox, self.proof, self.send, self.enabled = inbox, proof, send, enabled
        with inbox.lock, inbox.db:
            inbox.db.execute("""CREATE TABLE IF NOT EXISTS send_attempts(
                oid TEXT PRIMARY KEY, robot TEXT, session TEXT, generation INTEGER, digest TEXT)""")

    def send_once(self, robot_id, session, order):
        if self.enabled is not True or robot_id not in ROBOTS:
            return 'blocked'
        with self.inbox.lock:
            try:
                order = copy.deepcopy(order)
                validate_field_robot_order(order)
                OrderBook(MAP).check(order)
                oid = order['order_id']
                state = self.proof(robot_id, oid)
                if (self.inbox.active.get(robot_id) != (session, oid) or not isinstance(state, tuple)
                        or len(state) != 5 or state[0] != session or type(state[1]) is not int or state[1] < 1
                        or not all(flag is True for flag in state[2:])):
                    return 'blocked'
                digest = hashlib.sha256(_payload(order)).hexdigest()
                with self.inbox.db:
                    self.inbox.db.execute('INSERT INTO send_attempts VALUES (?,?,?,?,?)',
                                          (oid, robot_id, session, state[1], digest))
            except (ValueError, TypeError, KeyError, sqlite3.Error, OverflowError, RecursionError):
                return 'blocked'
            try:
                if (self.proof(robot_id, oid) != state or self.inbox.active.get(robot_id) != (session, oid)
                        or self.send(robot_id, order, state[1]) is not True):
                    return 'uncertain'
            except Exception:
                return 'uncertain'
            return 'pending'
