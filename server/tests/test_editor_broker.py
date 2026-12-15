"""Loopback-only MQTT -> FastAPI -> WebSocket. No AGV or shared broker."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
import paho.mqtt.client as mqtt
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from server.mqtt_client import MqttService
from server.physical_task_inbox import MAP, PhysicalTaskInbox
from server.tests.test_twin_broker_integration import (
    BROKER, free_port, loopback_environment, stop, wait_for_owned_broker,
)
from server.twin_websocket import router


@unittest.skipUnless(os.environ.get('AMQTT_TEST_PATH'), 'set AMQTT_TEST_PATH for a local broker')
class EditorBrokerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        ready = str(folder / 'ready')
        port = free_port()
        env = loopback_environment()
        env['PYTHONPATH'] = str(Path(os.environ['AMQTT_TEST_PATH']).resolve())
        python = getattr(sys, '_base_executable', sys.executable)
        broker = subprocess.Popen([python, '-c', BROKER, str(port), ready], env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stack.callback(stop, broker)
        wait_for_owned_broker(self, broker, ready)
        token = 'local-test-' + 'x' * 32
        self.headers = {'Authorization': 'Bearer ' + token}
        stack.enter_context(patch.dict(os.environ, AGV_TWIN_WEBSOCKET='1', AGV_RISK_SENSOR='1',
                                       AGV_OBSERVATION_API_TOKEN=token))
        self.app = FastAPI()
        self.app.include_router(router)
        self.app.state.demo_actions = Mock()
        service = MqttService('127.0.0.1', port, inbox=PhysicalTaskInbox(':memory:'))
        self.app.state.mqtt_service = service.start()
        stack.callback(service.stop)
        self.sender = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.sender.connect('127.0.0.1', port)
        self.sender.loop_start()
        stack.callback(self.sender.loop_stop)
        stack.callback(self.sender.disconnect)
        sock = stack.enter_context(socket.socket())
        sock.bind(('127.0.0.1', 0))
        self.url = 'ws://127.0.0.1:%d/ws/digital-twin?view=editor-v1' % sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(self.app, log_level='error', proxy_headers=False,
                                                    lifespan='off', ws='websockets-sansio'))
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        self.addAsyncCleanup(self.stop_http)
        for _ in range(150):
            if self.server.started and service.snapshot()['ready'] and self.sender.is_connected():
                return
            await asyncio.sleep(.04)
        self.fail('test fixture did not become ready')

    async def stop_http(self):
        self.server.should_exit = True
        await asyncio.wait_for(self.task, 5)
        self.assertEqual(self.app.state.demo_actions.mock_calls, [])

    def publish(self, topic, data):
        body = data if isinstance(data, str) else json.dumps(data)
        self.sender.publish('agv/' + topic, body, qos=1, retain=False)

    async def expect(self, ws, predicate):
        async with asyncio.timeout(5):
            while True:
                packet = json.loads(await ws.recv())
                self.assertEqual(packet['mode'], os.environ['AGV_TWIN_EDITOR_MODE'])
                if predicate(*packet['robots']):
                    return packet['robots']

    async def test_physical_no_control_wrong_origin_offline_and_missing_telemetry(self):
        os.environ['AGV_TWIN_EDITOR_MODE'] = 'PHYSICAL'
        for headers in ({}, dict(self.headers, Origin='http://example.test'),
                        dict(self.headers, Forwarded='for=127.0.0.1')):
            with self.assertRaises(InvalidStatus):
                async with connect(self.url, proxy=None, additional_headers=headers):
                    self.fail('unexpected access')
        async with connect(self.url, proxy=None, additional_headers=self.headers) as ws:
            self.publish('physical-1/conn', 'online')
            self.publish('physical-1/state', dict(status='OBSERVATION_ONLY', map_id=MAP,
                                                 robot_session='trial', ts=1, battery=None, pose=None))
            one, two = await self.expect(ws, lambda a,b: a['link'] == 'ONLINE')
            self.assertEqual(one['status'], 'OBSERVATION_ONLY')
            self.assertIsNone(one['position'])
            self.assertIsNone(two['position'])
            self.publish('physical-1/state', dict(status='IDLE', map_id=MAP, last_node='N01',
                                                 robot_session='trial', ts=2, battery=None,
                                                 pose=dict(x=466, y=148, th=None)))
            one, two = await self.expect(ws, lambda a,b: a['position'] is not None)
            self.assertAlmostEqual(one['position']['x'], .466)
            self.assertIsNone(one['position']['yaw'])
            self.assertIsNone(one['battery'])
            self.publish('physical-1/conn', 'offline')
            await self.expect(ws, lambda a,b: a['link'] == 'OFFLINE' and a['position'] is None)
            await ws.send('{}')
            with self.assertRaises(ConnectionClosed) as closed:
                while True:
                    await asyncio.wait_for(ws.recv(), 2)
            self.assertEqual(closed.exception.rcvd.code, 1008)

    async def test_simulated_distance_and_expired_or_wrong_positions(self):
        os.environ['AGV_TWIN_EDITOR_MODE'] = 'SIMULATION'
        async with connect(self.url, proxy=None, additional_headers=self.headers) as ws:
            state = dict(status='MOVING', map_id=MAP, battery=None, last_node='N07',
                         pose=dict(x=148, y=508, th=0), next_node='N01')
            self.publish('sim-r1/state', state)
            self.publish('sim-r1/risk_sensor', dict(distance_cm='15'))
            one, _ = await self.expect(ws, lambda a,b: bool(a['risk']))
            self.assertEqual(one['risk']['risk'], 75)
            self.assertEqual(one['plan'], ['N01'])
            await self.expect(ws, lambda a,b: a['link'] == 'STALE' and a['risk'] is a['position'] is None)
            self.publish('sim-r1/state', dict(state, map_id='wrong'))
            await self.expect(ws, lambda a,b: a['link'] == 'MAP ERROR' and a['position'] is None)
