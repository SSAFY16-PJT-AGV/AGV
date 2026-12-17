"""Isolated actual MQTT -> central FastAPI websocket integration."""
import asyncio
import json
import os
import socket
import unittest
from unittest.mock import patch

import paho.mqtt.client as mqtt
try:
    from amqtt.broker import Broker
except ImportError:
    Broker = None
from server.main import app
from server.mqtt_client import MqttService


@unittest.skipUnless(Broker is not None, 'install amqtt for isolated broker integration')
class BrokerRiskTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_broker_to_central_websocket(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        broker = Broker({'listeners': {'default': {'type': 'tcp', 'bind': '127.0.0.1:%d' % port}},
                         'sys_interval': 0, 'auth': {'allow-anonymous': True}})
        await broker.start()
        env = patch.dict(os.environ, {'AGV_RISK_SENSOR': '1', 'AGV_TWIN_WEBSOCKET': '1',
            'AGV_TWIN_ROBOT_ID': 'sim-r1', 'AGV_TWIN_POSE_MAP_ID': 'twin-validation-v1',
            'AGV_TWIN_UNREAL_TOKEN': ''})
        env.start()
        os.environ.pop('AGV_TWIN_ROBOT_MAP', None)
        old = app.state._state.copy()
        service = MqttService('127.0.0.1', port)
        sender = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        task = None
        try:
            service.start()
            for _ in range(100):
                if service.snapshot()['ready']:
                    break
                await asyncio.sleep(.05)
            self.assertTrue(service.snapshot()['ready'])
            app.state.mqtt_service = service
            incoming, outgoing = asyncio.Queue(), asyncio.Queue()
            scope = {'type': 'websocket', 'asgi': {'version': '3.0'}, 'scheme': 'ws',
                'path': '/ws/digital-twin', 'raw_path': b'/ws/digital-twin', 'query_string': b'',
                'root_path': '', 'headers': [], 'client': ('127.0.0.1', 1234),
                'server': ('127.0.0.1', 8000), 'subprotocols': []}
            await incoming.put({'type': 'websocket.connect'})
            task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
            self.assertEqual((await asyncio.wait_for(outgoing.get(), 2))['type'], 'websocket.accept')
            sender.connect('127.0.0.1', port, 30)
            sender.loop_start()
            sender.publish('agv/sim-r1/state', json.dumps({'last_node': 'N07', 'status': 'MOVING',
                'battery': .8, 'map_id': 'twin-validation-v1',
                'pose': {'x': 148, 'y': 508, 'th': 0}}), qos=0)
            state = json.loads((await asyncio.wait_for(outgoing.get(), 3))['text'])
            self.assertEqual(state['type'], 'robot.state')
            sender.publish('agv/sim-r1/risk_sensor', '{"distance_cm":"15"}', qos=0)
            risk = json.loads((await asyncio.wait_for(outgoing.get(), 3))['text'])
            self.assertEqual((risk['type'], risk['data']['risk'], risk['data']['x']), ('robot.risk', 75, .148))
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            sender.disconnect()
            sender.loop_stop()
            service.stop()
            app.state._state.clear()
            app.state._state.update(old)
            env.stop()
            await broker.shutdown()
