"""Observe the supervised editor.v1 stream without an external Unreal checkout."""
import json
import math
import secrets
import threading
import time

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from server.empty_trip import MAP


MAX_FRAME_AGE = .6


def _number(value, lo, hi):
    return type(value) in (float, int) and math.isfinite(value) and lo <= value <= hi


def _validate_robot(row, index):
    if row['id'] != 'AGV_0%d' % index or row['link'] not in ('OFFLINE', 'STALE', 'ONLINE'):
        raise ValueError('unexpected robot or link')
    pos = row['position']
    if pos is not None and (row['link'] != 'ONLINE' or not _number(pos['x'], -.04, 2.022)
                            or not _number(pos['y'], -.04, 1.056)
                            or (pos['yaw'] is not None and not _number(pos['yaw'], -180, 180))):
        raise ValueError('invalid editor pose')
    for key in ('node', 'waiting_for', 'reason', 'status'):
        if row[key] is not None and (not isinstance(row[key], str) or len(row[key]) > 32):
            raise ValueError(key)
    for key in ('plan', 'held'):
        items = row[key] or []
        if not isinstance(items, list) or len(items) > 32 or any(
                not isinstance(node, str) or len(node) > 12 for node in items):
            raise ValueError(key)
    if (row['risk'] is not None or (row['battery'] is not None and not _number(row['battery'], 0, 100))
            or (row['age'] is not None and not _number(row['age'], 0, 1e12))):
        raise ValueError('invalid editor metadata')


class FieldMonitor:
    """Only fresh round-tripped frames from this server can authorize supervision."""

    def __init__(self, port):
        self.port = port
        self.token = secrets.token_hex(32)
        self.slot = None
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._read, daemon=True, name='field-monitor')

    def accept(self, packet, now, wall):
        if (packet['type'] != 'editor.v1' or packet['map_id'] != MAP or packet['mode'] != 'PHYSICAL'
                or len(packet['robots']) != 2
                or not _number(packet['sent_at'], wall - MAX_FRAME_AGE, wall + .2)):
            raise ValueError('stale or foreign frame')
        for index, row in enumerate(packet['robots'], 1):
            _validate_robot(row, index)
        # A delayed or repeated frame must neither replace newer evidence nor
        # renew the supervision deadline. This socket has a single writer.
        previous = self.slot
        if previous and packet['sent_at'] <= previous[1]['sent_at']:
            return
        self.slot = (now - max(0., wall - packet['sent_at']), packet)

    def latest(self, now):
        slot = self.slot
        if slot is None:
            return None
        stamp, packet = slot
        if now < stamp:
            # The reader can publish between the caller sampling now and
            # taking this snapshot. Recheck once, without waiting or renewing it.
            now = time.monotonic()
        if stamp <= now < stamp + MAX_FRAME_AGE:
            return packet

    def start(self):
        self.thread.start()

    def _read(self):
        uri = 'ws://127.0.0.1:%d/ws/field-monitor' % self.port
        while not self.closed.is_set():
            try:
                with connect(uri, additional_headers={'Authorization': 'Bearer ' + self.token},
                             open_timeout=2, close_timeout=.3, proxy=None, compression=None,
                             max_queue=2, max_size=16384) as ws:
                    while not self.closed.is_set():
                        raw = ws.recv(timeout=1.5)
                        try:
                            self.accept(json.loads(raw), time.monotonic(), time.time())
                        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                            # Drop this message only. The previous frame still
                            # expires at its original deadline during a bad stream.
                            continue
            except (OSError, ValueError, TimeoutError, WebSocketException):
                # No synthetic heartbeat. A disconnected supervisor revokes new orders.
                pass
            finally:
                self.slot = None
            self.closed.wait(.4)

    def stop(self):
        self.closed.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2.5)
        self.slot = None
