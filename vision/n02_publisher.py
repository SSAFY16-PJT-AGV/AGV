#!/usr/bin/env python3
"""Relay N02 camera status to a Pi-local broker, without opening a camera."""
import argparse
import json
import shutil
import subprocess
import sys
import time
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit


TOPIC = 'vision/markers/N02'
LOOPBACK = '127.0.0.1'
MARKERS = (5, 6, 7, 8, 30, 31, 32, 33)
MAX_BYTES = 65536


def status_port(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'http' or parsed.hostname not in (LOOPBACK, 'localhost')
            or parsed.username is not None or parsed.port == 0
            or parsed.path != '/api/status' or parsed.query or parsed.fragment):
        raise argparse.ArgumentTypeError('expected http://127.0.0.1:PORT/api/status')
    return parsed.port or 80


def bounded(value, limit):
    if type(value) in (int, float) and 0 <= value <= limit:
        return value
    return None


def observation(data, now):
    offline = dict(shelf_id='N02', online=False, captured_at=now, fps=None, markers=[])
    if not isinstance(data, dict) or data.get('online') is not True:
        return offline
    age = bounded(data.get('age_s'), 3)
    raw = data.get('markers')
    if age is None or not isinstance(raw, list):
        return offline
    markers = []
    for item in raw:
        if not isinstance(item, dict) or type(item.get('id')) is not int:
            return offline
        if item['id'] in MARKERS:
            markers.append(dict(id=item['id'], px=bounded(item.get('px'), 65535)))
            if len(markers) > 64:
                return offline  # Truncating could hide a duplicate.
    return dict(shelf_id='N02', online=True, captured_at=now - age,
                fps=bounded(data.get('fps'), 1000), markers=markers)


def read_status(port):
    conn = HTTPConnection(LOOPBACK, port, timeout=1.5)
    try:
        conn.request('GET', '/api/status', headers={'Cache-Control': 'no-cache'})
        response = conn.getresponse()
        if response.status != 200:
            return None
        raw = response.read(MAX_BYTES + 1)
        return json.loads(raw.decode('utf-8')) if len(raw) <= MAX_BYTES else None
    except (HTTPException, OSError, ValueError, RecursionError):
        return None
    finally:
        conn.close()


def make_sender(port, *, topic=TOPIC, host=LOOPBACK, username=None, password=None, tls_ca=None):
    if not isinstance(host, str) or not host.strip() or not 1 <= port <= 65535:
        raise ValueError('Invalid MQTT connection settings')
    if password and not username:
        raise ValueError('MQTT_PASSWORD requires MQTT_USERNAME')
    if (username or password) and not tls_ca:
        raise ValueError('MQTT credentials require MQTT_TLS_CA')
    # Preserve the Pi's existing mosquitto_pub deployment. Use Paho if TLS or
    # credentials are configured so the password is never placed in argv.
    binary = shutil.which('mosquitto_pub') if not (username or password or tls_ca) else None
    if binary:
        command = [binary, '-h', host, '-p', str(port), '-t', topic, '-q', '1', '-s']

        def send(payload):
            subprocess.run(command, input=payload, check=True, timeout=2)
        return send

    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        raise RuntimeError('N02 requires mosquitto_pub or paho-mqtt on the Pi')

    def send(payload):
        # One connection per sample. Do not queue old frames for a later reconnect.
        client = (mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
                  if hasattr(mqtt, 'CallbackAPIVersion') else mqtt.Client())
        try:
            if username:
                client.username_pw_set(username, password)
            if tls_ca:
                client.tls_set(ca_certs=tls_ca)
            if hasattr(client, 'connect_timeout'):
                client.connect_timeout = 2
            client.connect(host, port)
            info = client.publish(topic, payload, qos=1, retain=False)
            deadline = time.monotonic() + 2
            while not info.is_published():
                if time.monotonic() >= deadline or client.loop(timeout=0.1) != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError('MQTT acknowledgment unavailable')
        finally:
            client.disconnect()
    return send


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, type=status_port, metavar='STATUS_URL')
    parser.add_argument('--mqtt-port', type=int, default=1883)
    parser.add_argument('--once', action='store_true', help='read one frame and exit')
    parser.add_argument('--dry-run', action='store_true', help='print JSON without connecting to MQTT')
    args = parser.parse_args()
    if not 1 <= args.mqtt_port <= 65535:
        parser.error('invalid MQTT port')
    if not args.dry_run:
        try:
            send = make_sender(args.mqtt_port)
        except RuntimeError as exc:
            parser.error(str(exc))
    previous = None
    while True:
        start = time.monotonic()
        requested_at = time.time()
        data = read_status(args.url)
        # Include the time spent reading HTTP in the age estimate.
        frame = observation(data, requested_at)
        if not frame['online'] or time.time() - frame['captured_at'] > 3:
            frame = observation(None, time.time())
        payload = json.dumps(frame, allow_nan=False, separators=(',', ':'))
        status = 'camera online' if frame['online'] else 'camera offline or status unavailable'
        try:
            if args.dry_run:
                print(payload, flush=True)
            else:
                send(payload.encode('utf-8'))
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            status = 'MQTT publish failed'
            if args.once:
                raise SystemExit(status)
        if status != previous:
            print('N02: ' + status, file=sys.stderr, flush=True)
            previous = status
        if args.once:
            return
        time.sleep(max(0, 1 - (time.monotonic() - start)))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
