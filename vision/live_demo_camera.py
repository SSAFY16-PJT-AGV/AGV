"""Drive the real shelf vision pipeline with deterministic, synthetic images.

Only use this fixture with a demo-owned MQTT broker. LAN tests require TLS and
dedicated credentials. It subscribes to
its demo robots' orders before publishing, stops on the scenario pickup order and
never sends shelf observations after that stop signal. No camera is opened.
"""

import argparse
import json
import re
import threading
import time
import uuid

from vision.shelf_inventory import PRODUCTS, SHELVES, ShelfInventory
from sim.live_demo_network import isolated_mqtt_settings


CAMERAS = {'N02': 'demo-n02', 'N06': 'demo-n06'}
SCENARIOS = {
    'customer-milk': {'cameras': CAMERAS, 'source': 'N02', 'slot': 5, 'marker': 30},
    'warehouse-milk': {'cameras': {'N01': 'demo-n01', 'N02': 'demo-n02'},
                       'source': 'N01', 'slot': 1, 'marker': 30},
    'warehouse-sort': {'cameras': {'N01': 'demo-n01', 'N03': 'demo-n03'},
                       'source': 'N01', 'slot': 2, 'marker': 31},
}
LOOPBACK = '127.0.0.1'


def _draw_marker(image, marker_id, x, y, size=60):
    import cv2
    from agv.perception.scene import marker_cells

    cells = marker_cells(marker_id) * 255
    marker = cv2.resize(cells, (size, size), interpolation=cv2.INTER_NEAREST)
    image[y - 10:y + size + 10, x - 10:x + size + 10] = 255
    image[y:y + size, x:x + size] = marker[:, :, None]


class ShelfCameraFixture:
    """One fixed image fixture calibrated through the real ShelfInventory class."""

    def __init__(self, shelf_id, camera_id=None, *, scenario='customer-milk'):
        import numpy as np

        if scenario not in SCENARIOS or shelf_id not in SCENARIOS[scenario]['cameras']:
            raise ValueError('unknown shelf for this camera fixture scenario')
        spec = SCENARIOS[scenario]
        self.shelf_id = shelf_id
        self.camera_id = spec['cameras'][shelf_id] if camera_id is None else camera_id
        reference = np.full((480, 800, 3), 230, np.uint8)
        _, x_grid = np.indices((280, 160))
        pattern = 90 + x_grid
        regions = []
        for i, slot_id in enumerate(SHELVES[shelf_id]):
            x = 20 + i * 200
            regions.append({'slot_id': slot_id, 'roi': [x, 30, x + 160, 310]})
            # All quadrants of the calibrated, empty shelf have visible texture.
            reference[30:310, x:x + 160] = pattern[:, :, None]
            _draw_marker(reference, slot_id, x + 50, 365)
        self.config = {'camera_id': self.camera_id, 'shelf_id': shelf_id,
                       'frame_size': [800, 480], 'empty_reference': 'synthetic-empty-reference',
                       'slots': regions}
        self.reference = reference
        self.image = reference.copy()
        if shelf_id == spec['source']:
            source_index = SHELVES[shelf_id].index(spec['slot'])
            _draw_marker(self.image, spec['marker'], 70 + source_index * 200, 100)
        self.inventory = ShelfInventory(self.config, self.reference)
        self._last_capture = None

    def capture(self, captured_at=None):
        """Decode actual marker images and emit a fresh calibrated slot capture."""
        return self.capture_bundle(captured_at)[0]

    def capture_bundle(self, captured_at=None):
        """Derive stock and the legacy N02 marker view from one detection."""
        from agv.perception.aruco import detect
        from vision.n02_camera import shortest_side
        from vision.n02_publisher import MARKERS, TOPIC

        captured_at = time.time() if captured_at is None else captured_at
        markers = detect(self.image)
        stock = self.inventory.observe(self.image, markers, captured_at)
        telemetry = None
        if self.shelf_id == 'N02':
            previous = self._last_capture
            elapsed = captured_at - previous if previous is not None else 0
            fps = round(1 / elapsed, 2) if elapsed >= .001 else None
            telemetry = (TOPIC, {'shelf_id': self.shelf_id, 'online': True, 'fps': fps,
                                 'captured_at': captured_at,
                                 'markers': [{'id': marker.id, 'px': shortest_side(marker.corners)}
                                             for marker in markers if marker.id in MARKERS]})
        self._last_capture = captured_at
        return stock, telemetry


def _demo_port(port):
    # The normal broker and the project's Pi forwarding ports must never be
    # used accidentally. The caller owns a separately started local broker.
    if type(port) is not int or not 1024 < port <= 65535 or port in (1883, 8883, 11883, 11884, 11885):
        raise ValueError('explicit demo-owned loopback broker port required')
    return port


def _pickup_order(message, topics, scenario='customer-milk'):
    if message.topic not in topics or message.retain or message.qos != 1:
        return None
    spec = SCENARIOS[scenario]
    try:
        if not isinstance(message.payload, bytes) or len(message.payload) > 64 * 1024:
            return None
        order = json.loads(message.payload.decode('utf-8'))
        action = order['action_at_end']
        order_id = order['order_id']
        if (order['map_id'] == 'mat_ssafy_v3@v0' and type(order['seq']) is int and order['seq'] == 1
                and isinstance(order_id, str) and order_id
                and action.get('type') in ('pick', 'load')
                and (action.get('slot_id') == spec['slot'] or action.get('shelf') == spec['source']
                     and action.get('slot') == (spec['slot'] - 1) % 4 + 1)
                and action.get('product_type', action.get('item')) == PRODUCTS[spec['marker']]):
            return order_id
    except (TypeError, ValueError, KeyError, AttributeError, UnicodeError, RecursionError):
        return None
    return None


def run(mqtt_port, robot_ids, *, camera_ids=None, stop_event=None, timeout=60.0,
        scenario='customer-milk', broker_host=LOOPBACK, broker_tls=False):
    """Publish fresh detector observations until a subscribed robot starts pickup.

    The caller must own the isolated broker at this port. The default is loopback;
    a private LAN address requires explicitly enabled test TLS credentials.
    """
    _demo_port(mqtt_port)
    connection = isolated_mqtt_settings(broker_host, tls=broker_tls)
    if isinstance(robot_ids, str):
        robot_ids = (robot_ids,)
    if (not isinstance(robot_ids, (list, tuple, set, frozenset)) or not robot_ids
            or any(not isinstance(robot, str) or re.fullmatch(r'physical-test-[A-Za-z0-9_.-]{1,36}', robot) is None
                   for robot in robot_ids)):
        raise ValueError('explicit demo robot IDs are required')
    if type(timeout) not in (int, float) or not 1 <= timeout <= 600:
        raise ValueError('invalid fixture timeout')
    if scenario not in SCENARIOS:
        raise ValueError('unknown camera fixture scenario')
    cameras = SCENARIOS[scenario]['cameras']
    camera_ids = cameras if camera_ids is None else camera_ids
    if not isinstance(camera_ids, dict) or set(camera_ids) != set(cameras):
        raise ValueError('explicit camera IDs for the selected fixture shelves are required')

    import paho.mqtt.client as mqtt

    fixtures = {shelf: ShelfCameraFixture(shelf, camera_ids[shelf], scenario=scenario) for shelf in cameras}
    topics = {'agv/{}/order'.format(robot) for robot in robot_ids}
    stopped = threading.Event()
    subscribed = threading.Event()
    failed = threading.Event()
    publication_lock = threading.Lock()
    pickup_order = []
    frames = dict.fromkeys(cameras, 0)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id='demo-camera-' + uuid.uuid4().hex[:12],
                         protocol=mqtt.MQTTv311, reconnect_on_failure=False)
    if connection['username']:
        client.username_pw_set(connection['username'], connection['password'])
        client.tls_set(ca_certs=connection['tls_ca'])

    def on_connect(c, _userdata, _flags, reason, _properties):
        if reason.is_failure or c.subscribe([(topic, 1) for topic in sorted(topics)])[0] != mqtt.MQTT_ERR_SUCCESS:
            failed.set()
            subscribed.set()

    def on_subscribe(_client, _userdata, _mid, reasons, _properties):
        if len(reasons) != len(topics) or any(reason.is_failure or reason.value != 1 for reason in reasons):
            failed.set()
        subscribed.set()

    def on_message(_client, _userdata, message):
        order_id = _pickup_order(message, topics, scenario)
        if order_id is not None:
            # Serialize the stop with the enqueue boundary, never with PUBACK
            # waiting. A concurrent capture that has not queued is discarded.
            with publication_lock:
                if not stopped.is_set():
                    pickup_order.append(order_id)
                    stopped.set()

    def on_disconnect(_client, _userdata, _flags, _reason, _properties):
        failed.set()
        stopped.set()
        subscribed.set()

    def externally_stopped():
        return stop_event is not None and stop_event.is_set()

    def publish_frame(topic, payload):
        encoded = json.dumps(payload, separators=(',', ':'), allow_nan=False).encode('utf-8')
        with publication_lock:
            if stopped.is_set() or externally_stopped():
                return False
            info = client.publish(topic, encoded, qos=1, retain=False)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('demo camera frame could not be queued')
        info.wait_for_publish(timeout=2)
        if not info.is_published():
            raise RuntimeError('demo camera frame PUBACK was not confirmed')
        return True

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.on_disconnect = on_disconnect
    client.connect_timeout = 3
    started = False
    try:
        if client.connect(connection['host'], mqtt_port, keepalive=10) != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError('demo camera MQTT connect failed')
        if client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError('demo camera MQTT loop failed')
        started = True
        if not subscribed.wait(5) or failed.is_set():
            raise RuntimeError('demo camera order subscription was not confirmed')
        deadline = time.monotonic() + timeout
        while not stopped.is_set() and not externally_stopped():
            if time.monotonic() >= deadline:
                raise TimeoutError('demo pickup command was not observed before fixture timeout')
            for shelf, fixture in fixtures.items():
                if stopped.is_set() or externally_stopped():
                    break
                observed, telemetry = fixture.capture_bundle()
                if telemetry is not None and not publish_frame(*telemetry):
                    break
                if not publish_frame('vision/shelf/' + shelf, observed):
                    break
                frames[shelf] += 1
            stopped.wait(.5)
        if failed.is_set():
            raise RuntimeError('demo broker connection lost during fixture run')
        return {'frames': frames, 'pickup_order': pickup_order[0] if pickup_order else None}
    finally:
        try:
            client.disconnect()
        finally:
            if started:
                client.loop_stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--isolated-loopback', '--isolated-test-broker', required=True, action='store_true',
                        help='confirm the port belongs to the separately started demo broker')
    parser.add_argument('--mqtt-port', required=True, type=int)
    parser.add_argument('--broker-host', default=LOOPBACK)
    parser.add_argument('--broker-tls', action='store_true')
    parser.add_argument('--robot-id', required=True, action='append')
    parser.add_argument('--scenario', choices=tuple(SCENARIOS), default='customer-milk')
    parser.add_argument('--camera-n02', default=CAMERAS['N02'])
    parser.add_argument('--camera-n06', default=CAMERAS['N06'])
    parser.add_argument('--camera-n01', default=SCENARIOS['warehouse-sort']['cameras']['N01'])
    parser.add_argument('--camera-n03', default=SCENARIOS['warehouse-sort']['cameras']['N03'])
    parser.add_argument('--timeout', type=float, default=60.0)
    args = parser.parse_args(argv)
    result = run(args.mqtt_port, args.robot_id,
                 camera_ids={shelf: getattr(args, 'camera_' + shelf.lower())
                             for shelf in SCENARIOS[args.scenario]['cameras']},
                 timeout=args.timeout, scenario=args.scenario, broker_host=args.broker_host,
                 broker_tls=args.broker_tls)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
