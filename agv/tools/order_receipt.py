# -*- coding: utf-8 -*-
"""Jetson Python 3.6+ diagnostic proposal, isolated from the fleet topics.

Subscribe only to agv-check/{session}/order over a local SSH tunnel. Check two
ordinary six-field orders independently, without committing or executing them.
AGV_READY and AGV_RECEIPT go only to stdout on the SSH channel.
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
import time


ROOT = Path(__file__).resolve().parents[2]


class Receiver(object):
    def __init__(self, root, session):
        if not re.fullmatch(r'[0-9a-f]{32}', session):
            raise ValueError('invalid diagnostic session')
        from agv.nav.navmap import NavMap
        self.nav = NavMap.load(root / 'maps/mat_ssafy_v3.json')
        self.map_ref = '%s@v%s' % (self.nav.map_id, self.nav.version if self.nav.version is not None else 0)
        config = json.loads((root / 'agv/config/perception.json').read_text(encoding='utf-8'))
        self.slots = {marker: (shelf, index) for shelf, markers in config['shelf']['shelf_ids'].items()
                      for index, marker in enumerate(markers, 1)}
        self.products = {name for name in config['objects'] if not name.startswith('_')}
        self.session = session
        self.topic = 'agv-check/' + session + '/order'
        self.mid = None
        self.ready = False
        self.seen = {}
        self.item = None

    def on_connect(self, client, userdata, flags, reason, properties=None):
        if reason != 0 or self.mid is not None:
            raise RuntimeError('diagnostic connection refused or repeated')
        rc, self.mid = client.subscribe(self.topic, qos=1)
        if rc != 0:
            raise RuntimeError('could not subscribe')

    def on_subscribe(self, client, userdata, mid, granted, properties=None):
        if self.ready or self.mid is None or mid != self.mid or list(granted) != [1]:
            raise RuntimeError('expected matching QoS 1 SUBACK')
        self.ready = True
        print('AGV_READY', flush=True)

    def on_message(self, client, userdata, message):
        from agv.link.orders import OrderBook
        from agv.link.task_msgs import decode_action
        if not self.ready or message.topic != self.topic or message.retain or message.qos != 1:
            raise ValueError('expected a fresh diagnostic order at QoS 1')
        # A fresh book per preflight avoids pretending that a pick has finished.
        decision = OrderBook(self.map_ref).check(message.payload)
        order = decision.order
        key = order['order_id']
        if key in self.seen:
            if self.seen[key] != decision.digest:
                raise ValueError('order ID reused with different content')
            return
        action = order['action_at_end']
        expected = 'place' if self.seen else 'pick'
        if (len(self.seen) >= 2 or key != self.session + '-' + expected
                or set(action) != {'type', 'slot_id', 'product_type'}
                or action['type'] != expected or action['product_type'] not in self.products):
            raise ValueError('expected a team pick then a place for a known product')
        self.nav.route_edges(order['nodes'])
        task = decode_action(action, order['nodes'], self.nav, slot_of=self.slots.get)
        if task is None or (self.item is not None and self.item != task.item):
            raise ValueError('missing or inconsistent shelf task')
        self.item = task.item
        self.seen[key] = decision.digest
        receipt = dict(order_id=key, seq=order['seq'], map_id=order['map_id'], digest=decision.digest,
                       action=task.action, shelf=task.shelf, slot=task.slot, item=task.item)
        print('AGV_RECEIPT ' + json.dumps(receipt, separators=(',', ':')), flush=True)


def receive(session, port, root=ROOT, timeout=60):
    if not 20000 <= port <= 59000 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('invalid diagnostic port or timeout')
    receiver = Receiver(root, session)
    import paho.mqtt.client as mqtt
    if getattr(mqtt, 'socks', None) is not None:
        proxy = mqtt.socks.get_default_proxy()
        if proxy and proxy[0] is not None:
            raise RuntimeError('diagnostic receiver requires direct loopback')
    options = dict(client_id='check-' + session, clean_session=True, protocol=mqtt.MQTTv311)
    if hasattr(mqtt, 'CallbackAPIVersion'):
        options['callback_api_version'] = mqtt.CallbackAPIVersion.VERSION2
    client = mqtt.Client(**options)
    client.on_connect = receiver.on_connect
    client.on_subscribe = receiver.on_subscribe
    client.on_message = receiver.on_message
    try:
        if client.connect('127.0.0.1', port, keepalive=15) != 0:
            raise RuntimeError('diagnostic connection failed')
        deadline = time.monotonic() + timeout
        while len(receiver.seen) < 2:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('diagnostic order timeout')
            if client.loop(timeout=min(remaining, 0.5)) != 0:
                raise RuntimeError('diagnostic connection lost')
    finally:
        client.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session', required=True)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--timeout', type=float, default=60)
    args = parser.parse_args()
    sys.path.insert(0, str(args.root.resolve()))
    # Paho can otherwise route even a literal loopback address through MQTT_PROXY.
    os.environ['NO_PROXY'] = os.environ['no_proxy'] = '127.0.0.1,localhost'
    try:
        receive(**vars(args))
    except Exception as error:
        print('AGV_ERROR ' + json.dumps(str(error)[:200]), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
