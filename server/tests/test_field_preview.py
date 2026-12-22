"""The preview tests use in-memory HTTP, a fake SSH pipe, and no camera."""
import asyncio
import os
import shlex
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from server import field_preview as view


BASE = 'http://127.0.0.1:8790'
PATH = '/field/preview/'
ORIGIN = {'Origin': BASE}
JPEG = b'\xff\xd8test\xff\xd9'


def peer(payload=b''):
    stream = asyncio.StreamReader()
    if payload:
        stream.feed_data(len(payload).to_bytes(4, 'big') + payload)
    return SimpleNamespace(stdin=Mock(drain=AsyncMock()), stdout=stream, kill=Mock(), communicate=AsyncMock(),
                           returncode=None)


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {'AGV_FIELD_SESSION': '1', 'AGV_SESSION_SSH': 'fake-ssh',
                                                'SSH_AUTH_SOCK': 'fake-agent'}, clear=True))
        self.enterContext(patch.object(view, 'dotenv_values', return_value={
            'PI_SSH_TARGET': 'pi@pi.invalid', 'PI_MQTT_PORT': '1883', 'PI_CAMERA_DEVICE': '/dev/video1'}))
        self.ssh = self.enterContext(patch.object(asyncio, 'create_subprocess_exec', new_callable=AsyncMock))
        self.ssh.return_value = peer(JPEG)
        self.app = FastAPI()
        self.app.include_router(view.router)
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=self.app, client=('127.0.0.1', 43100)), base_url=BASE))
        self.addAsyncCleanup(self.cleanup_preview)

    async def cleanup_preview(self):
        if hasattr(self.app.state, 'field_preview'):
            await self.app.state.field_preview.stop()

    async def start(self):
        result = await self.client.post(PATH + 'start', headers=ORIGIN)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers['cache-control'], 'no-store')
        return {'X-AGV-Preview': result.json()['key']}

    async def test_field_session_origin_and_local_access_required(self):
        start = PATH + 'start'
        self.assertEqual((await self.client.get(start)).status_code, 405)
        for bad in ({}, {'Origin': 'http://other.invalid'}, {**ORIGIN, 'X-Forwarded-For': '127.0.0.1'}):
            self.assertEqual((await self.client.post(start, headers=bad)).status_code, 403)
        with patch.dict(os.environ, AGV_FIELD_SESSION='0'):
            self.assertEqual((await self.client.post(start, headers=ORIGIN)).status_code, 404)
        with patch.dict(os.environ, AGV_OBSERVATION_API_TOKEN='x' * 32):
            self.assertEqual((await self.client.post(start, headers=ORIGIN)).status_code, 401)
        with patch.dict(os.environ, AGV_SESSION_SSH=''):
            self.assertEqual((await self.client.post(start, headers=ORIGIN)).status_code, 503)
        self.ssh.assert_not_called()

    async def test_frame_and_stop_require_the_owner_and_reopen(self):
        owner = await self.start()
        self.assertEqual((await self.client.post(PATH+'start', headers=ORIGIN)).status_code, 409)
        self.assertEqual((await self.client.get(PATH+'frame')).status_code, 404)
        self.assertEqual((await self.client.post(PATH+'stop', headers=owner)).status_code, 403)
        self.assertEqual((await self.client.post(PATH+'stop', headers=ORIGIN)).status_code, 404)
        for _ in range(20):
            frame = await self.client.get(PATH+'frame', headers=owner)
            if frame.status_code != 202:
                break
            await asyncio.sleep(.01)
        self.assertEqual(frame.content, JPEG)
        self.assertEqual(frame.headers['content-type'], 'image/jpeg')
        self.assertEqual(frame.headers['cache-control'], 'no-store')
        result = await self.client.post(PATH+'stop', headers={**ORIGIN, **owner})
        self.assertEqual(result.status_code, 204)
        self.ssh.return_value.kill.assert_called_once()
        self.assertIsNone(self.app.state.field_preview.frame)
        self.assertNotEqual(await self.start(), owner)
        self.assertEqual((await self.client.get(PATH+'frame', headers=owner)).status_code, 404)

    async def test_dead_viewer_releases_pipe_and_drops_image(self):
        with patch.object(view, 'IDLE_SECONDS', .05):
            owner = await self.start()
            task = self.app.state.field_preview.task
            await asyncio.wait_for(asyncio.wait([task]), timeout=2)
        self.ssh.return_value.kill.assert_called_once()
        self.assertIsNone(self.app.state.field_preview.frame)
        self.assertEqual((await self.client.get(PATH+'frame', headers=owner)).status_code, 410)

    async def test_server_shutdown_releases_pipe(self):
        async with self.app.router.lifespan_context(self.app):
            await self.start()
            await asyncio.sleep(.01)
        self.ssh.return_value.kill.assert_called_once()
        self.assertTrue(self.app.state.field_preview.task.done())

    async def test_unavailable_camera_retries_while_viewer_active(self):
        bad, good = peer(b'invalid'), peer(JPEG)
        self.ssh.side_effect = [bad, OSError(), OSError(), OSError(), good]
        with patch.object(view, 'RETRY_SECONDS', (.01, .02)):
            owner = await self.start()
            for _ in range(50):
                result = await self.client.get(PATH+'frame', headers=owner)
                if result.status_code == 200:
                    break
                await asyncio.sleep(.01)
        self.assertEqual(result.content, JPEG)
        self.assertEqual(self.ssh.call_count, 5)
        bad.kill.assert_called_once()
        good.stdin.write.assert_called_once_with(b'.')

    async def test_ssh_payload_is_capture_only_and_bounded(self):
        args = view._command()
        self.assertEqual(args[0], 'fake-ssh')
        self.assertEqual(args[-2], 'pi@pi.invalid')
        self.assertIn('BatchMode=yes', args)
        command = shlex.split(args[-1])
        self.assertEqual(command[0], 'python3')
        self.assertIn('watchdog', command[-2])
        self.assertEqual(command[-1], '/dev/video1')
        compile(command[-3], '<runtime>', 'exec')
        compile(command[-2], '<capture>', 'exec')
        self.assertIn('camera_lock(', command[-2])
        self.assertNotIn('mqtt', command[-2].lower())
        self.assertNotIn('imwrite(', command[-2].lower())
        self.ssh.assert_not_called()
