"""No hardware, broker or Paho installation required."""
from contextlib import redirect_stdout
from io import StringIO
import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agv.link.orders import parse
from agv.tools import order_receipt as probe


SESSION = 'a' * 32
TOPIC = 'agv-check/' + SESSION + '/order'


def order(phase):
    pick = phase == 'pick'
    nodes = ['D07', 'N07', 'N02', 'D02'] if pick else ['D02', 'N02', 'N03', 'J07', 'J06', 'N06', 'D06']
    return dict(order_id=SESSION + '-' + phase, map_id='mat_ssafy_v3@v0', seq=1,
                nodes=nodes, released_until=nodes[-1],
                action_at_end=dict(type=phase, product_type='milk', slot_id=5 if pick else 21))


def message(body, topic=TOPIC, qos=1, retain=False):
    return SimpleNamespace(topic=topic, qos=qos, retain=retain, payload=json.dumps(body).encode('utf-8'))


class Client(object):
    """Callback-compatible stub deliberately lacking publish and hardware methods."""
    def __init__(self, messages):
        self.messages = list(messages)
        self.calls = []

    def connect(self, host, port, keepalive):
        self.calls.append((host, port))
        self.on_connect(self, None, {}, 0)
        return 0

    def subscribe(self, topic, qos):
        self.calls.append((topic, qos))
        return 0, 7

    def loop(self, timeout):
        event = self.messages.pop(0)
        if event is None:
            self.on_subscribe(self, None, 7, (1,))
        else:
            self.on_message(self, None, event)
        return 0

    def disconnect(self):
        self.calls.append('disconnect')


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        self.output = StringIO()
        capture = redirect_stdout(self.output)
        capture.__enter__()
        self.addCleanup(capture.__exit__, None, None, None)
        self.receiver = probe.Receiver(probe.ROOT, SESSION)
        self.client = Client([])
        self.receiver.on_connect(self.client, None, {}, 0)

    def ready(self):
        self.receiver.on_subscribe(self.client, None, 7, [1])

    def deliver(self, body, **options):
        self.receiver.on_message(self.client, None, message(body, **options))

    def test_both_client_versions_only_subscribe_and_report_each_order_once(self):
        pick, place = order('pick'), order('place')
        for v2 in (False, True):
            client = Client([None, message(pick), message(pick), message(place)])
            mqtt = SimpleNamespace(MQTTv311=4)
            if v2:
                mqtt.CallbackAPIVersion = SimpleNamespace(VERSION2=2)

            def create(**options):
                self.assertEqual(options.get('callback_api_version'), 2 if v2 else None)
                self.assertTrue(options['clean_session'])
                return client
            mqtt.Client = create
            package = SimpleNamespace(client=mqtt)
            modules = {'paho': SimpleNamespace(mqtt=package), 'paho.mqtt': package, 'paho.mqtt.client': mqtt}
            with patch.dict(sys.modules, modules), redirect_stdout(StringIO()) as output:
                probe.receive(SESSION, 22000)
            self.assertEqual(client.calls, [('127.0.0.1', 22000), (TOPIC, 1), 'disconnect'])
            ready, first, second = output.getvalue().splitlines()
            self.assertEqual(ready, 'AGV_READY')
            for line, body, action, shelf in ((first, pick, 'load', 'N02'), (second, place, 'unload', 'N06')):
                prefix, raw = line.split(' ', 1)
                self.assertEqual(prefix, 'AGV_RECEIPT')
                self.assertEqual(json.loads(raw), dict(order_id=body['order_id'], seq=1, map_id=body['map_id'],
                                 digest=parse(body)[1], action=action, shelf=shelf, slot=1, item='milk'))

    def test_no_ready_until_matching_suback_and_no_retained_or_foreign_orders(self):
        with self.assertRaises(ValueError):
            self.deliver(order('pick'))
        for mid, qos in ((3, 1), (7, 0), (7, 128)):
            with self.assertRaises(RuntimeError):
                self.receiver.on_subscribe(self.client, None, mid, [qos])
        self.assertEqual(self.output.getvalue(), '')
        self.ready()
        for options in ({'topic': 'agv/physical-1/order'}, {'retain': True}, {'qos': 0}, {'qos': 2}):
            with self.assertRaises(ValueError):
                self.deliver(order('pick'), **options)
        self.assertEqual(self.output.getvalue(), 'AGV_READY\n')

    def test_order_and_task_validation(self):
        self.ready()
        pick = order('pick')
        action = pick['action_at_end']
        for bad in (order('place'), dict(pick, seq=2), dict(pick, map_id='other@v0'),
                    dict(pick, order_id='other-pick'), dict(pick, nodes=['D07', 'D02']),
                    dict(pick, action_at_end=dict(action, slot_id=21)),
                    dict(pick, action_at_end=dict(action, type='other')),
                    dict(pick, action_at_end=dict(action, product_type='unknown'))):
            with self.assertRaises(ValueError):
                self.deliver(bad)
        self.deliver(pick)
        with self.assertRaises(ValueError):
            self.deliver(dict(pick, action_at_end=dict(action, slot_id=6)))
        place = order('place')
        place['action_at_end']['product_type'] = 'egg'
        with self.assertRaises(ValueError):
            self.deliver(place)
        self.assertEqual(len(self.output.getvalue().splitlines()), 2)

    def test_invalid_endpoint_rejected_before_mqtt(self):
        for session, port, timeout in (('x' * 32, 22000, 1), (SESSION, 19999, 1),
                                       (SESSION, 59001, 1), (SESSION, 22000, 0), (SESSION, 22000, float('nan'))):
            with self.assertRaises(ValueError):
                probe.receive(session, port, timeout=timeout)


if __name__ == '__main__':
    unittest.main()
