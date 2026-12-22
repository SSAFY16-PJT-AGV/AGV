"""Python 3.6 diagnostic for an isolated, certificate-authenticated broker only.

No hardware, control imports, command subscriptions, retained messages or retries.
The operator provides a temporary client certificate and a dedicated broker CA.
"""
import hashlib
import json
import ssl
import threading
import time
import uuid


def state(root, session, timestamp):
    field = json.loads((root / 'maps/mat_ssafy_v3.json').read_bytes())
    encoded = json.dumps(field, sort_keys=True, ensure_ascii=True, allow_nan=False,
                         separators=(',', ':')).encode('ascii')
    if hashlib.sha256(encoded).hexdigest() != '49b7c415d60a2b6c1fcb8e107341f605872af39d5de2c5ae27ff375243879675':
        raise ValueError('unexpected V3 map')
    return dict(map_id='%s@v%s' % (field['map_id'], field['version']),
                robot_session=session, ts=timestamp, status='OBSERVATION_ONLY',
                pose=None, battery=None, last_node=None, edge=None, next_node=None,
                progress=None, dir=None, order_id=None, seq=None, released_until=None,
                rejected=None, error=None, carrying=None, task=None)


def observe(root, host, port, ca, cert, key):
    """Report ten heartbeats for the dedicated test ID, then disconnect."""
    import paho.mqtt.client as mqtt
    session = uuid.uuid4().hex[:16]
    report = state(root, session, time.time())
    context = ssl.create_default_context(cafile=str(ca))
    context.load_cert_chain(str(cert), str(key))
    connected = threading.Event()

    def ready(client, userdata, flags, rc):
        if rc == 0:
            connected.set()

    client = mqtt.Client(client_id='probe-' + session, clean_session=True, protocol=mqtt.MQTTv311)
    client.tls_set_context(context)
    client.on_connect = ready
    prefix = 'agv/physical-1/'
    client.will_set(prefix+'conn', 'offline', qos=1, retain=False)

    def send(kind, body, qos):
        info = client.publish(prefix+kind, body, qos=qos, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError('diagnostic publish failed')
        deadline = time.monotonic() + 4
        while not info.is_published():
            if time.monotonic() >= deadline or client.loop(timeout=0.2) != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('diagnostic publish incomplete')

    try:
        client.connect(host, port, keepalive=15)
        deadline = time.monotonic() + 5
        while not connected.is_set():
            if time.monotonic() >= deadline or client.loop(timeout=0.2) != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError('diagnostic connection not ready')
        send('conn', 'online', 1)
        for _ in range(10):
            report['ts'] = time.time()
            send('state', json.dumps(report, allow_nan=False), 0)
            time.sleep(0.2)
        send('conn', 'offline', 1)
        return session
    finally:
        client.disconnect()
