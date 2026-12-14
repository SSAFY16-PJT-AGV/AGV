"""Test-only, private broker and two fake receivers. No device topics."""
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
import uuid

import paho.mqtt.client as mqtt

from agv.link.orders import OrderBook
from server.physical_dispatch import PhysicalDispatch
from server.physical_task_inbox import MAP, PhysicalTaskInbox
from server.physical_task_store import PhysicalTaskStore
from server.tests.test_physical_dispatch import order, prepare
from server.tests.test_twin_broker_integration import (
    BROKER, connect_publisher, free_port, loopback_environment, stop,
    stop_publisher, wait_for_owned_broker,
)


@unittest.skipUnless(os.environ.get('AMQTT_TEST_PATH'), 'requires isolated aMQTT dependencies')
class PhysicalLoopbackTest(unittest.TestCase):
    def test_only_one_mock_receives_conflicting_orders_and_disconnect_holds(self):
        folder = tempfile.TemporaryDirectory(prefix='dispatch-doubles-')
        self.addCleanup(folder.cleanup)
        port = free_port()
        ready = str(Path(folder.name) / 'ready')
        env = loopback_environment()
        env['PYTHONPATH'] = os.environ['AMQTT_TEST_PATH']
        broker = subprocess.Popen(
            [getattr(sys, '_base_executable', sys.executable), '-c', BROKER, str(port), ready],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.addCleanup(stop, broker)
        wait_for_owned_broker(self, broker, ready)
        prefix = 'test/' + uuid.uuid4().hex + '/'
        robots = ('physical-1', 'physical-2')
        inboxes = {name: Queue() for name in robots}

        def connect(name=None):
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
            subscribed = Event()
            if name:
                client.on_message = lambda c, u, msg: inboxes[name].put((msg.retain, msg.payload))
                client.on_subscribe = lambda *args: subscribed.set()
            connect_publisher(client, port)
            self.addCleanup(stop_publisher, client)
            client.loop_start()
            if name:
                self.assertEqual(client.subscribe(prefix + name, qos=1)[0], mqtt.MQTT_ERR_SUCCESS)
                self.assertTrue(subscribed.wait(5))
            return client

        for robot in robots:
            connect(robot)
        publisher = connect()

        def publish(robot, payload):
            info = publisher.publish(prefix + robot, payload, qos=1, retain=False)
            info.wait_for_publish(timeout=5)
            return info.is_published()

        def fake_send(robot, body, generation):
            return generation == 1 and publish(robot, json.dumps(body))

        for winner, other in (robots, robots[::-1]):
            with self.subTest(winner=winner):
                box = PhysicalTaskInbox(':memory:')
                self.addCleanup(box.close)
                store = PhysicalTaskStore(box)
                store.seed({1: 'milk', 5: 'empty'})
                dispatch = PhysicalDispatch(store, enabled=True, clock=lambda: 10)
                leases = {r: prepare(dispatch, robot=r) for r in robots}
                body = order(oid='first-' + winner)
                with patch.object(dispatch._transport, 'send', fake_send):
                    self.assertEqual(dispatch.submit(winner, 's1', body, leases[winner]), 'pending')
                    self.assertEqual(dispatch.submit(other, 's1', order(oid='second'), leases[other]), 'blocked')
                    self.assertEqual(store.item(1), 'milk')
                    claims = store.claims()
                    self.assertTrue(claims)
                    dispatch.disconnect(winner)
                    self.assertEqual(store.status(body['order_id']), 'unknown')
                    self.assertEqual(store.claims(), claims)
                    self.assertEqual(dispatch.submit(winner, 's1', body, leases[winner]), 'blocked')
                # Same-topic fences avoid using sleep to infer non-delivery.
                for name in robots:
                    self.assertTrue(publish(name, b'end'))
                retained, payload = inboxes[winner].get(timeout=5)
                self.assertFalse(retained)
                self.assertEqual(OrderBook(MAP).check(json.loads(payload)).order, body)
                for name in robots:
                    self.assertEqual(inboxes[name].get(timeout=5), (False, b'end'))
