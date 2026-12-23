"""Receive fleet observations. Observations alone never grant drive permission.

The retained flag and received-live flags describe MQTT delivery, not physical
location, freshness or proof that an AGV is safe to move. All such decisions
require the agreed fleet protocol and independent safety interlocks.
"""
import copy
import json
import math
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from dotenv import load_dotenv
from server.mqtt_security import configure_mqtt_client, read_mqtt_security
from server.ultrasonic_risk import DistanceFilter
from server import n02_vision
from server.map_tracking import JetsonTracking, robot_mapping

# Temporary defensive limits; agree on operational limits with the team.
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_JSON_DEPTH = 32
MAX_ROBOT_ID_BYTES = 128
MAX_ROBOTS = 128
MAX_DIAGNOSTIC_DROPS = 2 ** 31 - 1


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('invalid JSON constant')


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('invalid JSON number')
    return number


def _within_json_depth(value):
    pending = [(value, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > MAX_JSON_DEPTH:
            return False
        children = current.values() if isinstance(current, dict) else current
        for child in children:
            if isinstance(child, (dict, list)):
                pending.append((child, depth + 1))
    return True


def _strings_are_utf8(value):
    """Reject unpaired Unicode surrogates in JSON keys and string values."""
    pending = [value]
    try:
        while pending:
            current = pending.pop()
            if isinstance(current, dict):
                pending.extend(current.keys())
                pending.extend(current.values())
            elif isinstance(current, list):
                pending.extend(current)
            elif isinstance(current, str):
                current.encode('utf-8', errors='strict')
    except UnicodeEncodeError:
        return False
    return True


def physical_risk_robot() -> str | None:
    """Resolve the single opted-in ultrasonic source before subscribing."""
    if os.getenv('AGV_RISK_PHYSICAL') != '1':
        return None
    slot = os.getenv('AGV_RISK_SLOT', '01')
    if slot not in ('01', '02'):
        raise ValueError('AGV_RISK_SLOT must be 01 or 02')
    targets = [robot for robot, agv in robot_mapping().items() if agv == 'AGV_' + slot]
    if len(targets) != 1 or not targets[0]:
        raise ValueError('Expected exactly one physical Jetson for AGV_' + slot)
    return targets[0]


class MqttService:
    """Background MQTT receiver; snapshots are copies protected by a lock."""

    def __init__(self, host, port, client=None, *, clock=None, inbox=None):
        self.inbox = inbox
        self._physical = {}
        if inbox is not None:
            from server.physical_evidence_observer import PhysicalObservation
            from server.physical_task_inbox import ROBOTS
            self._physical = {rid: PhysicalObservation() for rid in ROBOTS}
        self.host = host
        self.port = port
        self.client = client if client is not None else mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = self._on_subscribe
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect
        self._lock = threading.RLock()
        self._connected = False
        self._ready = False
        self._stopped = False
        self._pending_mid = None
        self._robots = {}
        self._twin_revisions = {}
        self._twin_received_at = {}
        # Physical mode always narrows the subscription, even if a demo flag is left set.
        self._risk_robot = physical_risk_robot()
        self._risk_enabled = self._risk_robot is not None or os.getenv('AGV_RISK_SENSOR') == '1'
        self._vision = n02_vision.Camera() if os.getenv('AGV_N02_CAMERA') == '1' else None
        self._shelf_markers = self._vision is not None and os.getenv('AGV_N02_SHELVES') == '1'
        self._tracking = JetsonTracking() if os.getenv('AGV_MAP_TRACKING') == '1' else None
        self._risk = {}
        self._risk_filters = {}
        self._risk_sequence = 0
        if clock is not None and not callable(clock):
            raise ValueError('clock must be callable')
        self._clock = clock or time.monotonic
        self._diagnostic_receipts = {}
        self._diagnostic_drops = dict.fromkeys(
            ('invalid_topic', 'invalid_size', 'invalid_payload', 'robot_limit', 'disconnected'), 0)

    def start(self):
        with self._lock:
            self._stopped = False
        if os.getenv('AGV_FIELD_SESSION') == '1' and self.host == '127.0.0.1':
            # Keep the local dashboard available even while the Pi is booting.
            self.client.reconnect_delay_set(1, 5)
            self.client.connect_async(self.host, self.port, keepalive=15)
        elif self.client.connect(self.host, self.port, keepalive=60) != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError('MQTT connection could not be initiated')
        try:
            result = self.client.loop_start()
            if result != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('MQTT network loop could not be started')
        except Exception:
            self.client.disconnect()
            raise
        return self

    def stop(self):
        with self._lock:
            self._stopped = True
        self._mark_disconnected()
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()
            if self.inbox is not None:
                self.inbox.close()

    def snapshot(self):
        with self._lock:
            return copy.deepcopy({'connected': self._connected, 'ready': self._ready,
                                  'robots': self._robots})

    def physical_observations(self):
        with self._lock:
            now = self._clock()
            return {'connected': self._connected, 'ready': self._ready,
                    'enabled': bool(self._physical),
                    'robots': {rid: stream.snapshot(now) for rid, stream in self._physical.items()}}

    def observation_diagnostics(self):
        """Return bounded receipt ages and drop counts, never message contents."""
        def receipt(meta, kind, now):
            saved = meta.get(kind)
            if saved is None:
                return {'age_seconds': None, 'last_delivery': 'not_received'}
            received, retained = saved
            age = None
            if (type(now) in (int, float) and type(received) in (int, float)
                    and math.isfinite(now) and math.isfinite(received) and now >= received):
                age = now - received
                if not math.isfinite(age):
                    age = None
            return {'age_seconds': age,
                    'last_delivery': 'retained' if retained else 'non_retained'}

        with self._lock:
            now = self._clock()
            robots = {robot: {'state': receipt(meta, 'state', now),
                              'connection': receipt(meta, 'connection', now)}
                      for robot, meta in self._diagnostic_receipts.items()}
            return {'connected': self._connected, 'ready': self._ready,
                    'robots': robots, 'dropped': dict(self._diagnostic_drops)}

    def _diagnostic_drop(self, category):
        with self._lock:
            self._diagnostic_drops[category] = min(
                MAX_DIAGNOSTIC_DROPS, self._diagnostic_drops[category] + 1)

    def twin_observation(self, robot_id):
        """Return a copied observation and its receive revision for the local twin."""
        with self._lock:
            return copy.deepcopy({
                'connected': self._connected, 'ready': self._ready,
                'observation': self._robots.get(robot_id),
                'revision': self._twin_revisions.get(robot_id, 0),
                'received_at': self._twin_received_at.get(robot_id),
            })

    def _mark_disconnected(self):
        with self._lock:
            if self._vision:
                self._vision.reset()
            if self._tracking:
                self._tracking.reset()
            if self.inbox is not None and self._connected:
                self.inbox.disconnect()
            self._connected = False
            self._ready = False
            self._pending_mid = None
            self._risk.clear()
            self._risk_filters.clear()
            for stream in self._physical.values():
                stream.disconnect()
            for observation in self._robots.values():
                observation['state_received_live'] = False
                observation['connection_received_live'] = False

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        self._mark_disconnected()
        if reason_code.is_failure:
            print('[MQTT] broker connection rejected', flush=True)
            return
        with self._lock:
            if self._stopped:
                return
            self._connected = True
            try:
                topics = [('agv/+/state', 0), ('agv/+/conn', 1)]
                if self._risk_enabled:
                    topics.append((f'agv/{self._risk_robot or "+"}/risk_sensor', 0))
                if self.inbox is not None:
                    topics.extend((topic, 1) for topic in self.inbox.topics)
                    topics.extend(('agv/' + rid + '/event', 1) for rid in self._physical)
                self._subscription_qos = tuple(qos for _, qos in topics)
                # Keep optional camera reports independent of the required vehicle grants.
                if self._vision:
                    topics.append((n02_vision.TOPIC, 1))
                    if self._shelf_markers:
                        topics.append((n02_vision.SHELVES, 1))
                if self._tracking and self._tracking.passive:
                    topics.append(('vision/jetson/+/patch', 0))
                result, mid = client.subscribe(topics)
            except OSError:
                self._mark_disconnected()
                print('[MQTT] subscription request failed', flush=True)
                return
            if result == mqtt.MQTT_ERR_SUCCESS:
                self._pending_mid = mid
            else:
                print('[MQTT] subscription request failed', flush=True)

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        with self._lock:
            if not self._connected or mid != self._pending_mid:
                return
            self._pending_mid = None
            required = len(self._subscription_qos)
            passive = self._tracking is not None and self._tracking.passive
            complete = len(reason_codes) == (required + int(self._vision is not None)
                                             + int(self._shelf_markers) + int(passive))
            self._ready = complete and all(
                not code.is_failure and (not self._physical or getattr(code, 'value', None) == qos)
                for code, qos in zip(reason_codes, self._subscription_qos))
            if self._vision:
                self._vision.ready = complete and not reason_codes[required].is_failure
                self._vision.shelves_ready = (self._vision.ready and self._shelf_markers
                                              and not reason_codes[required + 1].is_failure)
            if passive:
                self._tracking.patch_ready = complete and not reason_codes[-1].is_failure
            if not self._ready:
                print('[MQTT] subscription rejected', flush=True)

    def vision_snapshot(self):
        with self._lock:
            camera = copy.deepcopy(self._vision.snapshot()) if self._vision else None
            if self._tracking:
                camera = camera or n02_vision.empty('disconnected')
                camera['tracking'] = self._tracking.snapshot(self._connected and self._ready)
                if (os.getenv('AGV_FIELD02_DISPLAY')=='1' and self._tracking.passive
                        and self._tracking.robots.get('physical-2')=='AGV_02'
                        and os.getenv('AGV_RISK_SLOT')=='02' and not os.getenv('AGV_SIM_CONFIG')):
                    from server.trial_tracking import overlay
                    camera['tracking']=overlay(camera['tracking'], self._tracking.layout)
            return camera

    def _invalid_observation(self, parts, message, category):
        with self._lock:
            if self._tracking and parts[2] == 'state' and not message.retain:
                self._tracking.invalidate(parts[1])
            self._diagnostic_drop(category)

    def _on_message(self, client, userdata, message):
        if self._shelf_markers and message.topic == n02_vision.SHELVES:
            with self._lock:
                if message.retain or not self._connected or not self._vision.shelves_ready:
                    return
                try:
                    if len(message.payload) > 2048:
                        raise ValueError('oversized shelf marker observation')
                    self._vision.update_shelves(json.loads(message.payload.decode('utf-8'),
                        object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant,
                        parse_float=_finite_float))
                except (ValueError, RecursionError, OverflowError):
                    self._vision.frame.pop('shelf_marker_ids', None)
            return
        if self._vision and message.topic == n02_vision.TOPIC:
            with self._lock:
                if message.retain or not self._connected or not self._vision.ready:
                    return
                try:
                    if len(message.payload) > 8192:
                        raise ValueError('oversized camera message')
                    self._vision.update(json.loads(message.payload.decode('utf-8'),
                                        object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant,
                                        parse_float=_finite_float))
                except (ValueError, RecursionError, OverflowError):
                    self._vision.frame = n02_vision.empty('invalid')
                    self._vision.deadline = None
            return
        if self.inbox is not None and message.topic in self.inbox.topics:
            with self._lock:
                if self._connected and not self._stopped:
                    try:
                        self.inbox.ingest(message.topic, message.payload, retained=message.retain,
                                          received_at=time.time())
                    except sqlite3.Error:
                        self.inbox.disconnect()
                        self._diagnostic_drop('invalid_payload')
            return
        if self._risk_enabled and isinstance(message.topic, str) and message.topic.endswith('/risk_sensor'):
            self._on_risk(message)
            return
        if not isinstance(message.topic, str):
            self._diagnostic_drop('invalid_topic')
            return
        parts = message.topic.split('/')
        if (self._tracking and self._tracking.passive and len(parts) == 4
                and parts[:2] == ['vision', 'jetson'] and parts[3] == 'patch'):
            with self._lock:
                if message.retain or not self._tracking.patch_ready or parts[2] not in self._tracking.robots:
                    return
                try:
                    if len(message.payload) > 512:
                        raise ValueError('oversized patch observation')
                    data = json.loads(message.payload.decode('utf-8'), object_pairs_hook=_unique_pairs,
                                      parse_constant=_invalid_constant, parse_float=_finite_float)
                except (ValueError, RecursionError, OverflowError):
                    data = None
                self._tracking.accept_patch(parts[2], data)
            return
        if (len(parts) == 3 and parts[0] == 'agv' and parts[1] in self._physical
                and parts[2] == 'event'):
            with self._lock:
                if self._connected and self._ready and not self._stopped:
                    self._physical[parts[1]].observe_event(message, self._clock())
            return
        if len(parts) != 3 or parts[0] != 'agv' or not parts[1] or parts[2] not in ('state', 'conn'):
            self._diagnostic_drop('invalid_topic')
            return
        try:
            if len(parts[1].encode('utf-8')) > MAX_ROBOT_ID_BYTES or len(message.payload) > MAX_PAYLOAD_BYTES:
                self._invalid_observation(parts, message, 'invalid_size')
                return
        except UnicodeEncodeError:
            self._diagnostic_drop('invalid_topic')
            return
        try:
            text = message.payload.decode('utf-8')
            if parts[2] == 'state':
                value = json.loads(text, object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant,
                                   parse_float=_finite_float)
                if (not isinstance(value, dict) or not _within_json_depth(value)
                        or not _strings_are_utf8(value)):
                    self._invalid_observation(parts, message, 'invalid_payload')
                    return
            else:
                value = text
                if value not in ('online', 'offline'):
                    self._diagnostic_drop('invalid_payload')
                    return
        except (UnicodeDecodeError, ValueError, RecursionError):
            self._invalid_observation(parts, message, 'invalid_payload')
            return
        with self._lock:
            if not self._connected:
                self._diagnostic_drop('disconnected')
                return
            if self.inbox is not None and not message.retain:
                self.inbox.observe_live(parts[1], parts[2], value)
            stream = self._physical.get(parts[1])
            if stream is not None:
                if message.retain is not False or not self._ready:
                    return
                if parts[2] == 'state':
                    if not stream.observe(value, self._clock()):
                        self._diagnostic_drop('invalid_payload')
                        return
                else:
                    stream.connection(value == 'online')
                    if parts[1] in self._robots:
                        self._robots[parts[1]]['state_received_live'] = False
            if parts[1] not in self._robots and len(self._robots) >= MAX_ROBOTS:
                self._diagnostic_drop('robot_limit')
                return
            if self._tracking and self._ready:
                self._tracking.accept(parts[1], parts[2], value, message.retain)
            observation = self._robots.setdefault(parts[1], {
                'state': None, 'state_received_live': False,
                'connection_report': None, 'connection_received_live': False,
            })
            received = self._clock()
            meta = self._diagnostic_receipts.setdefault(parts[1], {})
            meta['state' if parts[2] == 'state' else 'connection'] = (received, bool(message.retain))
            if parts[2] == 'state':
                observation['state'] = value
                observation['state_received_live'] = not message.retain
                self._twin_revisions[parts[1]] = self._twin_revisions.get(parts[1], 0) + 1
                # Twin consumers compare against the process monotonic clock;
                # the diagnostic test clock is an independent time domain.
                self._twin_received_at[parts[1]] = time.monotonic()
            else:
                observation['connection_report'] = value
                observation['connection_received_live'] = not message.retain

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self._mark_disconnected()

    def risk_observation(self, robot_id):
        with self._lock:
            return copy.deepcopy(self._risk.get(robot_id))

    def _on_risk(self, message):
        parts = message.topic.split('/')
        if (len(parts) != 3 or parts[0] != 'agv' or parts[2] != 'risk_sensor'
                or message.retain or len(message.payload) > 512):
            return
        if self._risk_robot is not None:
            if parts[1] != self._risk_robot:
                return
        elif re.fullmatch(r'sim-[A-Za-z0-9_-]{1,60}', parts[1], flags=re.ASCII) is None:
            return
        try:
            data = json.loads(message.payload.decode('utf-8'), object_pairs_hook=_unique_pairs,
                              parse_constant=_invalid_constant, parse_float=_finite_float)
            if not isinstance(data, dict) or set(data) != {'distance_cm'}:
                raise ValueError('invalid sensor payload')
            raw = data['distance_cm']
        except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
            raw = 'UNKNOWN'
        with self._lock:
            if not self._connected or not self._ready:
                return
            if parts[1] not in self._risk_filters and len(self._risk_filters) >= MAX_ROBOTS:
                return
            filt = self._risk_filters.setdefault(parts[1], DistanceFilter())
            previous = self._risk.get(parts[1])
            if previous is not None and time.monotonic() - previous['received_at'] > 1:
                filt.values.clear()
            distance = filt.add(raw)
            self._risk_sequence += 1
            self._risk[parts[1]] = {'revision': self._risk_sequence,
                                    'received_at': time.monotonic(), 'distance': distance}


def start_mqtt():
    env_path = Path(__file__).resolve().parent.parent / '.env'
    load_dotenv(env_path)
    host = os.getenv('MQTT_HOST')
    port = os.getenv('MQTT_PORT')
    if not host or not port:
        raise RuntimeError('MQTT_HOST and MQTT_PORT must be set')
    try:
        port = int(port)
    except ValueError as error:
        raise RuntimeError('MQTT_PORT must be a valid port number') from error
    if not 1 <= port <= 65535:
        raise RuntimeError('MQTT_PORT must be a valid port number')
    if os.getenv('AGV_PHYSICAL_OBSERVE') == '1':
        from server.physical_task_inbox import PhysicalTaskInbox
        path = os.getenv('AGV_PHYSICAL_DB')
        if not path:
            raise ValueError('AGV_PHYSICAL_DB is required for observation')
        inbox = PhysicalTaskInbox(path)
        try:
            bindings = json.loads(os.getenv('AGV_PHYSICAL_BINDINGS', '{}'), object_pairs_hook=_unique_pairs)
            for robot, pair in bindings.items():
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError('expected session and order')
                inbox.bind(robot, *pair)
        except Exception:
            inbox.close()
            raise
        service = MqttService(host, port, inbox=inbox)
    else:
        service = MqttService(host, port)
    configure_mqtt_client(service.client, *read_mqtt_security())
    return service.start()


def stop_mqtt(service):
    service.stop()
