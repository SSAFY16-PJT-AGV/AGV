import asyncio
import json
import os
import unittest
from unittest.mock import patch

from server.main import app
from server.mqtt_client import MqttService
from server.tests.test_mqtt_client import FakeClient, message, reason


class UltrasonicRiskTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {'AGV_RISK_SENSOR': '1', 'AGV_TWIN_WEBSOCKET': '1',
            'AGV_TWIN_ROBOT_ID': 'sim-r1', 'AGV_TWIN_POSE_MAP_ID': 'twin-validation-v1',
            'AGV_TWIN_UNREAL_TOKEN': ''})
        self.env.start()
        os.environ.pop('AGV_TWIN_ROBOT_MAP', None)
        self.old = app.state._state.copy()
        self.client = FakeClient()
        self.service = MqttService('localhost', 1883, client=self.client)
        self.client.on_connect(self.client, None, None, reason(), None)
        self.client.on_subscribe(self.client, None, 17, [reason(), reason(), reason()], None)
        app.state.mqtt_service = self.service
        self.incoming, self.outgoing = asyncio.Queue(), asyncio.Queue()
        scope = {'type': 'websocket', 'asgi': {'version': '3.0'}, 'scheme': 'ws',
            'path': '/ws/digital-twin', 'raw_path': b'/ws/digital-twin', 'query_string': b'',
            'root_path': '', 'headers': [], 'client': ('127.0.0.1', 1234),
            'server': ('127.0.0.1', 8000), 'subprotocols': []}
        await self.incoming.put({'type': 'websocket.connect'})
        self.task = asyncio.create_task(app(scope, self.incoming.get, self.outgoing.put))
        self.assertEqual((await asyncio.wait_for(self.outgoing.get(), 1))['type'], 'websocket.accept')

    async def asyncTearDown(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        app.state._state.clear()
        app.state._state.update(self.old)
        self.env.stop()

    def send(self, topic, value, retained=False):
        self.client.on_message(self.client, None, message(topic, value, retained))

    async def test_sensor_with_fresh_pose_reaches_existing_websocket(self):
        self.assertIn(('agv/+/risk_sensor', 0), self.client.subscriptions[0])
        self.send('agv/sim-r1/state', {'last_node': 'N07', 'status': 'MOVING', 'battery': 0.8,
            'map_id': 'twin-validation-v1', 'pose': {'x': 148, 'y': 508, 'th': 0}})
        self.assertEqual(json.loads((await asyncio.wait_for(self.outgoing.get(), 1))['text'])['type'], 'robot.state')
        self.send('agv/sim-r1/risk_sensor', {'distance_cm': '15.0'})
        result = json.loads((await asyncio.wait_for(self.outgoing.get(), 1))['text'])
        self.assertEqual(result['type'], 'robot.risk')
        self.assertEqual(result['data'], {'agv_id': 'sim-r1', 'distance_cm': 15.0,
            'risk': 75, 'status': 'HIGH', 'x': .148, 'y': .508, 'yaw': 0})

    async def test_unknown_retained_or_missing_pose_never_creates_risk(self):
        self.send('agv/sim-r1/risk_sensor', {'distance_cm': '15'}, retained=True)
        self.send('agv/sim-r1/risk_sensor', {'distance_cm': '15'})
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.outgoing.get(), .3)

    async def test_old_pose_cannot_be_used_after_reconnect(self):
        self.send('agv/sim-r1/state', {'last_node': 'N07', 'status': 'IDLE', 'battery': .8,
            'map_id': 'twin-validation-v1', 'pose': {'x': 148, 'y': 508, 'th': 0}})
        await asyncio.wait_for(self.outgoing.get(), 1)
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.client.on_connect(self.client, None, None, reason(), None)
        self.client.on_subscribe(self.client, None, 17, [reason(), reason(), reason()], None)
        self.send('agv/sim-r1/risk_sensor', {'distance_cm': '10'})
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.outgoing.get(), .3)
        self.send('agv/sim-r1/state', {'last_node': 'N07', 'status': 'IDLE', 'battery': .8,
            'map_id': 'twin-validation-v1', 'pose': {'x': 148, 'y': 508, 'th': 0}})
        await asyncio.wait_for(self.outgoing.get(), 1)
        self.send('agv/sim-r1/risk_sensor', {'distance_cm': '9'})
        sent = json.loads((await asyncio.wait_for(self.outgoing.get(), 1))['text'])
        self.assertEqual((sent['type'], sent['data']['risk']), ('robot.risk', 100))
        self.send('agv/sim-r1/state', {'last_node': 'N07', 'status': 'IDLE', 'battery': .8,
            'map_id': 'twin-validation-v1', 'pose': {'x': 148, 'y': 508, 'th': 0}})
        await asyncio.wait_for(self.outgoing.get(), 1)
        self.send('agv/sim-r1/risk_sensor', {'distance_cm': 'UNKNOWN'})
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.outgoing.get(), .3)
