"""MQTT transport for explicitly configured field devices.

The caller owns the durable order/inventory journal and motion authorization.
The connection and PUBACK are transport evidence only. Device topic ownership
must be enforced by the broker's per-device authentication and ACLs.
"""
import json
import math
import os
import re
import threading
from contextlib import nullcontext

import paho.mqtt.client as mqtt

from server.field_robot_contract import validate_field_robot_order
from server.mqtt_security import configure_mqtt_client, read_mqtt_security
from server.order_publisher import _payload, _validate_json
from server.subscription_retry import SubscriptionRetry
from server.team_shelf_order_slots import PRODUCT_MARKERS


MAX_PAYLOAD = 64 * 1024
DEVICE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z', re.ASCII)
SHELF_ID = re.compile(r'N0[1-6]\Z', re.ASCII)
ROBOT_TOPICS = {'state': 0, 'conn': 1, 'event': 1, 'task': 1, 'shelf': 1}


class LivePublishError(RuntimeError):
    """An order was not confirmed by the broker; never automatically resend it."""


def _device_id(value):
    return isinstance(value, str) and DEVICE_ID.fullmatch(value) is not None


def _shelf_id(value):
    return isinstance(value, str) and SHELF_ID.fullmatch(value) is not None


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value == value.strip()
            and all(32 <= ord(ch) != 127 for ch in value))


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 10**12 and math.isfinite(value)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate JSON field')
        result[key] = value
    return result


def _json(payload):
    value = json.loads(payload.decode('utf-8'), object_pairs_hook=_pairs)
    if not isinstance(value, dict):
        raise ValueError('JSON object required')
    _validate_json(value)
    return value


def _camera(data, shelf, camera):
    if (set(data) != {'camera_id', 'capture_id', 'captured_at', 'shelf_id', 'slots'}
            or data['camera_id'] != camera or data['shelf_id'] != shelf
            or not _identifier(data['capture_id']) or not _number(data['captured_at'])
            or not isinstance(data['slots'], list) or len(data['slots']) != 4):
        raise ValueError('invalid camera observation')
    expected = set(range(4 * (int(shelf[1:]) - 1) + 1, 4 * int(shelf[1:]) + 1))
    seen = set()
    for row in data['slots']:
        if (not isinstance(row, dict) or set(row) != {'slot_id', 'state', 'product_type', 'marker_id'}
                or type(row['slot_id']) is not int or row['slot_id'] not in expected
                or row['slot_id'] in seen):
            raise ValueError('invalid or duplicate camera slot')
        state, product, marker = row['state'], row['product_type'], row['marker_id']
        if state == 'occupied':
            if (not isinstance(product, str) or product not in PRODUCT_MARKERS
                    or type(marker) is not int or marker != PRODUCT_MARKERS[product]):
                raise ValueError('invalid product marker')
        elif state not in ('empty', 'unknown') or product is not None or marker is not None:
            raise ValueError('invalid unknown/empty camera slot')
        seen.add(row['slot_id'])


def _shelf_body(data):
    if (not isinstance(data, dict) or not _shelf_id(data.get('shelf'))
            or type(data.get('seen')) is not bool or not isinstance(data.get('slots'), list)
            or len(data['slots']) != 4):
        raise ValueError('invalid robot shelf observation')
    base = 4 * (int(data['shelf'][1:]) - 1)
    seen = set()
    for row in data['slots']:
        if (not isinstance(row, dict) or type(row.get('slot')) is not int
                or not 1 <= row['slot'] <= 4 or row['slot'] in seen
                or type(row.get('slot_id')) is not int or row['slot_id'] != base + row['slot']):
            raise ValueError('invalid robot shelf slot')
        state, product = row.get('state'), row.get('product_type')
        if state == 'occupied':
            if (not isinstance(product, str) or product not in PRODUCT_MARKERS
                    or type(row.get('marker_id')) is not int or row['marker_id'] != PRODUCT_MARKERS[product]):
                raise ValueError('invalid robot product marker')
        elif state not in ('empty', 'unknown') or product is not None or row.get('marker_id') is not None:
            raise ValueError('invalid robot slot state')
        seen.add(row['slot'])


def _robot(data, kind):
    if not _identifier(data.get('robot_session')) or not _identifier(data.get('map_id')):
        raise ValueError('robot session and map are required')
    if kind == 'state':
        required = {'ts', 'map_id', 'robot_session', 'status', 'last_node', 'edge', 'next_node',
                    'carrying', 'task', 'order_id', 'seq', 'released_until', 'error', 'rejected'}
        edge = data.get('edge')
        order, seq, released = data.get('order_id'), data.get('seq'), data.get('released_until')
        capabilities = data.get('task_capabilities')
        if (not required.issubset(data)
                or not _number(data.get('ts')) or data.get('status') not in ('IDLE', 'MOVING', 'WAITING', 'WORKING', 'ERROR')
                or (data.get('last_node') is not None and not _identifier(data['last_node']))
                or (data.get('next_node') is not None and not _identifier(data['next_node']))
                or (edge is not None and (not isinstance(edge, list) or len(edge) != 2
                                           or any(not _identifier(node) for node in edge)))
                or (data['carrying'] is not None and (not isinstance(data['carrying'], str)
                                                     or data['carrying'] not in PRODUCT_MARKERS))
                or (data['task'] is not None and not isinstance(data['task'], dict))
                or (data['error'] is not None and not isinstance(data['error'], str))
                or (data['rejected'] is not None and not isinstance(data['rejected'], dict))
                or (order is None and (seq is not None or released is not None))
                or (order is not None and (not _identifier(order) or type(seq) is not int
                                           or seq < 1 or not _identifier(released)))
                or (capabilities is not None and (not isinstance(capabilities, dict)
                    or set(capabilities) != {'observe', 'pick_place'}
                    or any(type(value) is not bool for value in capabilities.values())))
                or (data.get('battery') is not None and not (_number(data['battery']) and data['battery'] <= 1))):
            raise ValueError('invalid robot state')
        return
    if not _identifier(data.get('event_id')) or not _identifier(data.get('order_id')):
        raise ValueError('event and order identifiers are required')
    if kind == 'event':
        if (set(data) != {'type', 'event_id', 'robot_session', 'order_id', 'seq', 'map_id',
                          'stopped_at', 'cleared_resources'}
                or data['type'] != 'rear_clear' or type(data['seq']) is not int or data['seq'] < 1
                or not _identifier(data['stopped_at']) or not isinstance(data['cleared_resources'], list)):
            raise ValueError('invalid rear-clear event')
        if any(not isinstance(row, list) or len(row) != 2 or row[0] not in ('node', 'edge', 'zone')
               or not _identifier(row[1]) for row in data['cleared_resources']):
            raise ValueError('invalid cleared resource')
    elif kind == 'shelf':
        if data.get('type') != 'shelf_state' or data.get('phase') not in ('before', 'after') or not _number(data.get('ts')):
            raise ValueError('invalid robot shelf event')
        _shelf_body(data)
    elif kind == 'task':
        if (data.get('type') != 'task_result' or data.get('action') not in ('load', 'unload', 'observe')
                or data.get('result') not in ('done', 'failed') or not _shelf_id(data.get('shelf'))
                or not _number(data.get('ts'))):
            raise ValueError('invalid task result')
        if data['action'] != 'observe':
            slot = data.get('slot')
            if (type(slot) is not int or not 1 <= slot <= 4 or type(data.get('slot_id')) is not int
                    or data['slot_id'] != 4 * (int(data['shelf'][1:]) - 1) + slot):
                raise ValueError('invalid task slot')
        if data.get('shelf_state') is not None:
            _shelf_body(data['shelf_state'])
            if data['shelf_state']['shelf'] != data['shelf']:
                raise ValueError('task result shelf differs')


def _new_client(purpose):
    # Only the observation client may reconnect. A one-shot order client must
    # never reconnect and replay a queued QoS 1 command after uncertainty.
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311,
                       clean_session=True, reconnect_on_failure=(purpose == 'receiver'),
                       manual_ack=(purpose == 'receiver'))


class LiveMqtt:
    """Field transport with an explicit allowlist and reconnect generation.

    ``on_message(kind, source, payload, generation)`` is called for live,
    structurally validated packets, plus retained connection reports.
    ``source`` is the robot ID or shelf ID. Retained connection reports are
    transport observations only; a robot still needs a fresh live state.
    Callers must check that generation, session, order and occupancy still
    match their journal. ``on_disconnect(generation)`` invalidates old proofs.
    The callback must be quick and persist QoS 1 effects before returning.
    """
    def __init__(self, host, port, robots, cameras, *, on_message, on_disconnect,
                 enabled=False, security=None, client_factory=None, on_invalid=None):
        if enabled is not True:
            raise ValueError('explicit live MQTT enablement required')
        if not isinstance(host, str) or not host.strip() or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('valid MQTT host and port required')
        if (not isinstance(robots, (dict, list, tuple, set, frozenset))
                or any(not _device_id(robot) or robot.lower().startswith('sim-') for robot in robots)):
            raise ValueError('explicit physical robot allowlist required')
        if (not isinstance(cameras, dict) or not cameras
                or any(not _shelf_id(shelf) or not _device_id(camera) for shelf, camera in cameras.items())):
            raise ValueError('explicit camera-to-shelf allowlist required')
        if (not callable(on_message) or not callable(on_disconnect)
                or on_invalid is not None and not callable(on_invalid)):
            raise ValueError('live MQTT callbacks are required')
        self.host, self.port = host, port
        self.robots, self.cameras = frozenset(robots), dict(cameras)
        self.security = read_mqtt_security() if security is None else tuple(security)
        if len(self.security) != 3:
            raise ValueError('invalid MQTT security configuration')
        username, _password, tls_ca = self.security
        if host.lower() not in ('127.0.0.1', '::1', 'localhost') and not (username and tls_ca):
            raise ValueError('non-loopback live broker requires MQTT_USERNAME and MQTT_TLS_CA')
        self._on_packet, self._on_lost, self._on_invalid = on_message, on_disconnect, on_invalid
        self._factory = client_factory or _new_client
        self._topics = {f'agv/{robot}/{kind}': (kind, robot, qos)
                        for robot in self.robots for kind, qos in ROBOT_TOPICS.items()}
        self._topics.update({f'vision/shelf/{shelf}': ('vision', shelf, 1) for shelf in self.cameras})
        self._subscriptions = [(topic, self._topics[topic][2]) for topic in sorted(self._topics)]
        self._lock = threading.RLock()
        self._receiver = None
        self._connected = False
        self._ready = threading.Event()
        self._generation = 0
        self._pending_mid = None
        self._subscription_retry = SubscriptionRetry(self._lock, self._retry_subscription)
        self._early_conn = {}
        self._attempts = set()

    @classmethod
    def from_env(cls, robots, cameras, **kwargs):
        port = os.getenv('MQTT_PORT', '')
        if not port.isdecimal():
            raise ValueError('MQTT_PORT is required for live MQTT')
        return cls(os.getenv('MQTT_HOST'), int(port), robots, cameras, **kwargs)

    @property
    def generation(self):
        with self._lock:
            return self._generation

    @property
    def ready(self):
        with self._lock:
            return self._connected and self._ready.is_set()

    def snapshot(self):
        with self._lock:
            return {'connected': self._connected, 'ready': self.ready, 'generation': self._generation}

    def _client(self, purpose):
        client = self._factory(purpose)
        configure_mqtt_client(client, *self.security)
        return client

    def start(self):
        with self._lock:
            if self._receiver is not None:
                raise RuntimeError('live MQTT receiver already started')
            client = self._client('receiver')
            self._receiver = client
            client.on_connect = self._connected_callback
            client.on_subscribe = self._subscribed_callback
            client.on_message = self._message_callback
            client.on_disconnect = self._disconnected_callback
        try:
            if os.getenv('AGV_FIELD_SESSION') == '1' and self.host == '127.0.0.1' and not self.robots:
                # Field observation only. One-shot command clients never retry.
                client.reconnect_delay_set(1, 5)
                client.connect_async(self.host, self.port, keepalive=15)
            elif client.connect(self.host, self.port, keepalive=15) != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('live MQTT connect failed')
            if client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('live MQTT loop start failed')
        except BaseException:
            self.stop()
            raise
        return self

    def _invalidate(self, client):
        with self._lock:
            if client is not self._receiver or not self._connected:
                return None
            self._connected = False
            self._pending_mid = None
            self._subscription_retry.reset()
            self._early_conn.clear()
            self._ready.clear()
            self._generation += 1
            generation = self._generation
        self._on_lost(generation)
        return generation

    def stop(self):
        with self._lock:
            client = self._receiver
        if client is None:
            return
        try:
            self._invalidate(client)
        finally:
            with self._lock:
                self._receiver = None
            try:
                client.disconnect()
            finally:
                client.loop_stop()

    def _connected_callback(self, client, _userdata, _flags, reason, _properties):
        # A second connection can only establish a new generation. Never
        # carry state or order authority across a reconnect.
        self._invalidate(client)
        with self._lock:
            if client is not self._receiver or getattr(reason, 'is_failure', True):
                return
            self._generation += 1
            self._connected = True
            self._ready.clear()
            self._subscribe(client)

    def _subscribe(self, client):
        try:
            result, mid = client.subscribe(self._subscriptions)
        except Exception:
            result = mqtt.MQTT_ERR_UNKNOWN
        if result == mqtt.MQTT_ERR_SUCCESS:
            self._pending_mid = mid
        else:
            self._subscription_retry.schedule()

    def _retry_subscription(self):
        if self._receiver is not None and self._connected and self._pending_mid is None:
            self._subscribe(self._receiver)

    def _subscribed_callback(self, client, _userdata, mid, reasons, _properties):
        with self._lock:
            if (client is not self._receiver or not self._connected or self._pending_mid is None
                    or mid != self._pending_mid):
                return
            self._pending_mid = None
            if (len(reasons) != len(self._subscriptions)
                    or any(reason.is_failure or reason.value != qos
                           for reason, (_topic, qos) in zip(reasons, self._subscriptions))):
                # There has been no ready generation on this connection yet.
                # Drop partial early reports and re-request on the same socket
                # instead of disconnecting Paho's reconnecting receiver loop.
                self._early_conn.clear()
                self._subscription_retry.schedule()
                return
            reports = tuple(self._early_conn.items())
            self._early_conn.clear()
            generation = self._generation
            self._ready.set()
            self._subscription_retry.reset()
        try:
            for robot, value in reports:
                self._on_packet('conn', robot, value, generation)
        except Exception:
            self._break_connection(client)

    def _disconnected_callback(self, client, _userdata, _flags, _reason, _properties):
        self._invalidate(client)

    def _break_connection(self, client):
        """Stop consuming when delivery or runtime state becomes uncertain."""
        try:
            self._invalidate(client)
        finally:
            if client is self._receiver:
                client.disconnect()

    def _ack(self, client, message):
        if message.qos == 1 and client.is_connected():
            if client.ack(message.mid, message.qos) != mqtt.MQTT_ERR_SUCCESS:
                self._break_connection(client)

    def _message_callback(self, client, _userdata, message):
        with self._lock:
            ready = client is self._receiver and self.ready
            generation = self._generation
            pending = client is self._receiver and self._connected and self._pending_mid is not None
        name = getattr(message, 'topic', None)
        topic = self._topics.get(name) if isinstance(name, str) else None
        if not ready:
            # MQTT permits retained or live publications before SUBACK. A
            # robot may already be online when we start, and its conn message
            # is published only on connect. Buffer this observational report
            # for the pending generation, but never use an early state/order.
            if (pending and topic is not None and topic[0] == 'conn'
                    and type(message.retain) is bool and type(message.qos) is int and message.qos == 1
                    and message.payload in (b'online', b'offline')):
                buffered = False
                with self._lock:
                    if (client is self._receiver and self._pending_mid is not None
                            and self._generation == generation):
                        self._early_conn[topic[1]] = message.payload.decode('ascii')
                        buffered = True
                if buffered:
                    self._ack(client, message)
                    return
            # Other retained data is historical, not a live observation.
            # Read-only field mode has no robot work to reconcile. Discard
            # pre-ready camera frames with ACKs so repeated partial SUBACKs
            # cannot fill the broker's QoS 1 in-flight window.
            if (client is self._receiver and (message.retain is True
                    or not self.robots and topic is not None and topic[0] == 'vision'
                    and type(message.qos) is int and message.qos == 1)):
                self._ack(client, message)
            return
        try:
            if (topic is None or type(message.retain) is not bool
                    or message.retain and topic[0] != 'conn'
                    or type(message.qos) is not int or message.qos != topic[2]
                    or not isinstance(message.payload, bytes) or not 0 < len(message.payload) <= MAX_PAYLOAD):
                raise ValueError('invalid or non-live MQTT delivery')
            kind, source, _qos = topic
            if kind == 'conn':
                if message.payload not in (b'online', b'offline'):
                    raise ValueError('invalid connection report')
                data = message.payload.decode('ascii')
            else:
                data = _json(message.payload)
                if kind == 'vision':
                    _camera(data, source, self.cameras[source])
                else:
                    _robot(data, kind)
        except (AttributeError, TypeError, ValueError, RecursionError, OverflowError):
            # A malformed *live* report from an allowed topic invalidates its
            # previous evidence. It may not leave a stale good observation as
            # authorization to enqueue another movement.
            try:
                if (self._on_invalid is not None and topic is not None and message.retain is False
                        and type(message.qos) is int and message.qos == topic[2]):
                    self._on_invalid(topic[0], topic[1], generation)
                if client is self._receiver:
                    self._ack(client, message)
            except Exception:
                self._break_connection(client)
            return
        with self._lock:
            if client is not self._receiver or not self.ready or generation != self._generation:
                return
        try:
            self._on_packet(kind, source, data, generation)
            self._ack(client, message)
        except Exception:
            # The runtime may have failed partway through its durable callback.
            # Revoke transport readiness and require reconciliation, not retry.
            self._break_connection(client)

    def publish_order(self, robot_id, order, *, timeout=5.0, expected_generation=None, can_publish=None,
                      publish_guard=None):
        """Send once on a fresh client, and require PUBACK in the same generation."""
        if robot_id not in self.robots:
            raise ValueError('robot is not in the live allowlist')
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError('invalid publish timeout')
        if expected_generation is not None and type(expected_generation) is not int:
            raise ValueError('invalid expected MQTT generation')
        if can_publish is not None and not callable(can_publish):
            raise ValueError('invalid live publication guard')
        if publish_guard is not None and not callable(publish_guard):
            raise ValueError('invalid live publication guard context')
        validate_field_robot_order(order)
        payload = _payload(order)
        key = (robot_id, order['order_id'], order['seq'])
        with self._lock:
            generation = self._generation
            if not self.ready or (expected_generation is not None and expected_generation != generation):
                raise LivePublishError('live MQTT generation is no longer ready')
            if key in self._attempts:
                raise LivePublishError('order was already attempted; reconcile before any further action')
            self._attempts.add(key)
        client = self._client('publisher')
        connected = threading.Event()
        lost = threading.Event()

        def on_connect(_client, _userdata, _flags, reason, _properties):
            if not reason.is_failure:
                connected.set()
            else:
                lost.set()

        def on_disconnect(_client, _userdata, _flags, _reason, _properties):
            lost.set()

        client.on_connect, client.on_disconnect = on_connect, on_disconnect
        try:
            if getattr(client, '_reconnect_on_failure', None) is not False:
                raise LivePublishError('order client must disable reconnect')
            if client.connect(self.host, self.port, keepalive=15) != mqtt.MQTT_ERR_SUCCESS:
                raise LivePublishError('order client connect failed')
            if client.loop_start() != mqtt.MQTT_ERR_SUCCESS or not connected.wait(timeout) or lost.is_set():
                raise LivePublishError('order connection was not confirmed')
            # The runtime can hold its state/occupancy fence from the final
            # authorization check through enqueue, always taking its own lock
            # before ours. Do not hold either lock during the PUBACK wait.
            with publish_guard() if publish_guard is not None else nullcontext():
                if can_publish is not None and can_publish() is not True:
                    raise LivePublishError('live order authorization changed before enqueue')
                with self._lock:
                    if not self.ready or self._generation != generation or lost.is_set():
                        raise LivePublishError('live MQTT generation changed before enqueue')
                    info = client.publish(f'agv/{robot_id}/order', payload, qos=1, retain=False)
                    if info.rc != mqtt.MQTT_ERR_SUCCESS:
                        raise LivePublishError('order enqueue outcome is uncertain')
            info.wait_for_publish(timeout=timeout)
            with self._lock:
                if (not info.is_published() or lost.is_set() or not self.ready
                        or self._generation != generation):
                    raise LivePublishError('order PUBACK outcome is uncertain')
            return {'broker_acked': True, 'generation': generation}
        except LivePublishError:
            raise
        except Exception as exc:
            raise LivePublishError('order publish outcome is uncertain') from exc
        finally:
            try:
                client.disconnect()
            finally:
                client.loop_stop()
