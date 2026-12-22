"""Local, click-to-start Pi webcam preview. No inventory or MQTT publisher."""
import asyncio
from contextlib import asynccontextmanager, suppress
import inspect
import os
import secrets
import shlex
import subprocess

from dotenv import dotenv_values
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from server.observation_access import require_local_observation_access
from server.tools import pi_control, session_ssh


HEADERS = {'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY',
           'Cross-Origin-Resource-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff'}
IDLE_SECONDS = 8
RETRY_SECONDS = (1, 2, 4, 8, 15)

# Only this small capture loop runs on the Pi. Reuse the publisher's exact
# device lock and Python selection without loading its MQTT or inventory code.
CAPTURE = """
import cv2, os, select, sys, threading, time
from contextlib import contextmanager
from pathlib import Path

def camera_device():
    devices = []
    for node in Path('/sys/class/video4linux').glob('video*'):
        label = (node/'name').read_text().lower()
        if (node/'index').read_text().strip() == '0' and any(
                x in label for x in ('c720', 'c270', '046d:0825')):
            devices.append('/dev/' + node.name)
    if len(devices) != 1:
        sys.exit(2)
    return devices[0]

def watchdog():
    # EOF means SSH closed. A silent transport must not leave V4L2 busy,
    # even if a disconnected camera blocks the OpenCV capture call.
    while select.select([0], [], [], 15)[0] and os.read(0, 4096):
        pass
    os._exit(0)

threading.Thread(target=watchdog, daemon=True).start()
device, name = camera_source(sys.argv[1], None, windows=False)
folder = Path(os.environ.get('XDG_RUNTIME_DIR') or Path.home())
with camera_lock(folder / ('.agv-shelf-' + name + '.lock'), windows=False):
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    try:
        if not cap.isOpened():
            sys.exit(2)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        due = 0
        while cap.grab():
            if time.monotonic() < due:
                continue
            due = time.monotonic() + 0.25
            ok, frame = cap.retrieve()
            if not ok:
                break
            ok, jpeg = cv2.imencode('.jpg', cv2.resize(frame, (800, 450)), [cv2.IMWRITE_JPEG_QUALITY, 75])
            if not ok:
                break
            sys.stdout.buffer.write(jpeg.nbytes.to_bytes(4, 'big') + jpeg.tobytes())
    finally:
        cap.release()
"""


def _command():
    if not os.getenv('AGV_SESSION_SSH') or not os.getenv('SSH_AUTH_SOCK'):
        raise RuntimeError('Pi SSH session unavailable')
    from vision import n02_camera, pi_runtime
    settings = dotenv_values(session_ssh.SETTINGS, interpolate=False)
    target = pi_control.ssh_args(settings)[-1]
    device = settings.get('PI_CAMERA_DEVICE') or ''
    script = ('from pathlib import Path\nfrom contextlib import contextmanager\n'
              + inspect.getsource(n02_camera.camera_source)
              + inspect.getsource(n02_camera.camera_lock) + CAPTURE)
    boot = ('import os, subprocess, sys, contextlib\nfrom pathlib import Path\n'
            + inspect.getsource(pi_runtime.usable) + inspect.getsource(pi_runtime.choose_python)
            + 'with contextlib.redirect_stdout(sys.stderr):\n    python = str(choose_python())\n'
            + 'os.execv(python, [python, "-B", "-u", "-c", sys.argv[1], sys.argv[2]])')
    remote = shlex.join(['python3', '-B', '-u', '-c', boot, script, device])
    return session_ssh.batch(['ssh.exe', '-T', '-o', 'HostKeyAlgorithms=ssh-ed25519', target, remote])


async def _jpeg(reader):
    size = int.from_bytes(await reader.readexactly(4), 'big')
    if not 4 <= size <= 512 * 1024:
        raise ValueError('invalid preview frame size')
    data = await reader.readexactly(size)
    if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
        raise ValueError('invalid preview frame')
    return data


class Preview:
    def __init__(self, args):
        self.key = secrets.token_hex(16)
        self.frame = None
        self.retries = 0
        self.status = '연결 중'
        self.task = asyncio.create_task(self._run(args))
        self.idle = None
        self.touch()

    def touch(self):
        if self.idle:
            self.idle.cancel()
        self.idle = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.task.cancel)

    async def _read(self, args):
        process = await asyncio.create_subprocess_exec(
            *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            while True:
                self.frame = await asyncio.wait_for(_jpeg(process.stdout), 5 if self.frame else 25)
                process.stdin.write(b'.')
                await asyncio.wait_for(process.stdin.drain(), 2)
                self.retries = 0
                self.status = '영상 수신 중'
        finally:
            self.frame = None
            process.stdin.close()
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await process.communicate()

    async def _run(self, args):
        try:
            while True:
                try:
                    self.status = '연결 중'
                    await self._read(args)
                except (OSError, ValueError, EOFError, TimeoutError):
                    delay = RETRY_SECONDS[min(self.retries, len(RETRY_SECONDS) - 1)]
                    self.retries += 1
                    self.status = f'영상 수신 실패 · USB 연결과 사용 중인 앱을 확인하세요. {delay}초 후 재시도'
                    await asyncio.sleep(delay)
        except asyncio.CancelledError:
            self.status = '미리보기 꺼짐'
            raise
        finally:
            self.frame = None
            self.idle.cancel()

    async def stop(self):
        self.idle.cancel()
        if not self.task.cancelling():
            self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        self.frame = None
        self.status = '미리보기 꺼짐'


@asynccontextmanager
async def _lifespan(app):
    try:
        yield
    finally:
        preview = getattr(app.state, 'field_preview', None)
        if preview:
            await preview.stop()


async def _access(request: Request):
    require_local_observation_access(request)
    if os.getenv('AGV_FIELD_SESSION') != '1':
        raise HTTPException(404, headers=HEADERS)
    if request.method == 'POST' and len(request.headers.getlist('origin')) != 1:
        raise HTTPException(403, headers=HEADERS)


router = APIRouter(prefix='/field/preview', dependencies=[Depends(_access)], lifespan=_lifespan)


def _owned(request):
    preview = getattr(request.app.state, 'field_preview', None)
    if not preview or request.headers.getlist('x-agv-preview') != [preview.key]:
        raise HTTPException(404, headers=HEADERS)
    return preview


@router.post('/start')
async def start(request: Request):
    current = getattr(request.app.state, 'field_preview', None)
    if current and not current.task.done():
        raise HTTPException(409, headers=HEADERS)
    try:
        args = _command()
    except (OSError, ValueError, RuntimeError):
        raise HTTPException(503, 'Pi 인증 세션과 장비 등록을 확인하세요.', headers=HEADERS) from None
    preview = request.app.state.field_preview = Preview(args)
    return JSONResponse({'key': preview.key}, headers=HEADERS)


@router.get('/frame')
async def frame(request: Request):
    preview = _owned(request)
    if preview.task.done():
        raise HTTPException(410, preview.status, headers=HEADERS)
    preview.touch()
    if preview.frame is None:
        return JSONResponse({'status': preview.status}, status_code=202, headers=HEADERS)
    return Response(preview.frame, media_type='image/jpeg', headers=HEADERS)


@router.post('/stop')
async def stop(request: Request):
    await _owned(request).stop()
    return Response(status_code=204, headers=HEADERS)
