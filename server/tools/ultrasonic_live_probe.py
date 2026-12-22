"""Loopback-only ESP32 observation with a synthetic pose and no order runtime."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import os
import secrets
import socket
import sys
import time

import paho.mqtt.client as mqtt
from server.ultrasonic_risk import DistanceFilter
from server.twin_websocket import MAX_OBSERVATION_AGE_SECONDS


@contextmanager
def environment(port):
    previous = os.environ.copy()
    try:
        for key in ('AGV_SIM_CONFIG', 'MQTT_USERNAME', 'MQTT_PASSWORD', 'MQTT_TLS_CA',
                    'AGV_PHYSICAL_BINDINGS', 'AGV_PHYSICAL_DB'):
            os.environ.pop(key, None)
        os.environ.update(MQTT_HOST='127.0.0.1', MQTT_PORT=str(port), AGV_RISK_SENSOR='1',
                          AGV_TWIN_WEBSOCKET='1', AGV_TWIN_ROBOT_MAP='{"sim-r1":"AGV_01","sim-r2":"AGV_02"}',
                          AGV_TWIN_UNREAL_TOKEN=secrets.token_urlsafe(32),
                          AGV_TWIN_POSE_MAP_ID='twin-validation-v1', PYTHON_DOTENV_DISABLED='1',
                          AGV_PHYSICAL_EXECUTE='0', AGV_PHYSICAL_OBSERVE='0')
        yield
    finally:
        for key in set(os.environ) - previous.keys():
            del os.environ[key]
        os.environ.update(previous)


def position(client):
    state = {'last_node': 'N07', 'status': 'IDLE', 'battery': 1,
             'map_id': 'twin-validation-v1', 'pose': {'x': 148, 'y': 508, 'th': 0}}
    client.publish('agv/sim-r1/state', json.dumps(state), qos=0, retain=False)


def valid(distance, age):
    return (0 <= age <= MAX_OBSERVATION_AGE_SECONDS and
            DistanceFilter().add(str(distance)) is not None)


@asynccontextmanager
async def central(host, port):
    from amqtt.broker import Broker
    import uvicorn
    from server.main import app
    broker = Broker({'listeners': {'default': {'type': 'tcp', 'bind': '%s:%d' % (host, port)}},
                     'sys_interval': 0, 'auth': {'allow-anonymous': True}})
    await broker.start()
    try:
        with socket.socket() as listener:
            listener.bind((host, 0))
            http_port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, host=host, port=http_port,
                                                    log_level='warning', proxy_headers=False))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                for _ in range(100):
                    if task.done():
                        raise RuntimeError('isolated app stopped during startup')
                    service = getattr(app.state, 'mqtt_service', None)
                    if server.started and service and service.snapshot()['ready']:
                        yield 'ws://%s:%d/ws/digital-twin' % (host, http_port)
                        return
                    await asyncio.sleep(.1)
                raise RuntimeError('central MQTT subscription timed out')
            finally:
                server.should_exit = True
                await task
    finally:
        await broker.shutdown()


async def run(host='127.0.0.1', port=18884, timeout=150):
    if host != '127.0.0.1':
        raise ValueError('probe is restricted to IPv4 loopback')
    import websockets
    with environment(port):
        async with central(host, port) as url:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            try:
                client.connect(host, port, 30)
                client.loop_start()
                async with websockets.connect(url, proxy=None, origin='http://127.0.0.1',
                        additional_headers={'X-AGV-Twin-Token': os.environ['AGV_TWIN_UNREAL_TOKEN']}) as ws:
                    print('Synthetic sim-r1 pose, waiting for ESP32 readings on MQTT port', port, flush=True)

                    async def observe():
                        while True:
                            position(client)
                            sent = time.monotonic()
                            try:
                                raw = await asyncio.wait_for(ws.recv(), .2)
                            except asyncio.TimeoutError:
                                continue
                            msg = json.loads(raw)
                            if msg.get('type') == 'robot.risk' and valid(
                                    msg['data'].get('distance_cm'), time.monotonic() - sent):
                                return msg
                            await asyncio.sleep(.2)
                    result = await asyncio.wait_for(observe(), timeout)
                    print('Synthetic position + sensor observation', json.dumps(result), flush=True)
                    return result
            finally:
                client.disconnect()
                client.loop_stop()


if __name__ == '__main__':
    asyncio.run(run(sys.argv[1] if len(sys.argv) > 1 else '127.0.0.1'))
