"""Local real-state dashboard and digital-twin projection for the live runtime."""
import asyncio
import secrets
import os

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from server.live_twin import LiveTwinGap
from server.observation_access import require_local_observation_access


router = APIRouter()


@router.get('/live/status')
def status(request: Request):
    require_local_observation_access(request)
    runtime = getattr(request.app.state, 'live_runtime', None)
    if runtime is None:
        raise HTTPException(503, 'Live inventory runtime unavailable')
    return JSONResponse(runtime.snapshot(), headers={'Cache-Control': 'no-store'})


async def stream_live_twin(websocket, runtime):
    if runtime is None:
        await websocket.close(code=1008)
        return
    # Reuse the direct-local HTTP observation policy and its optional bearer
    # token. Browser Origin is additionally bound to an explicitly set token.
    origins = websocket.headers.getlist('origin')
    if origins:
        configured = os.environ.get('AGV_TWIN_UNREAL_TOKEN', '')
        supplied = websocket.headers.getlist('x-agv-twin-token')
        if (origins != ['http://127.0.0.1'] or len(supplied) != 1
                or len(configured) < 32 or not secrets.compare_digest(configured.encode(), supplied[0].encode())):
            await websocket.close(code=1008)
            return
    scope = dict(websocket.scope, type='http', scheme='http',
                 headers=[(name, value) for name, value in websocket.scope['headers'] if name.lower() != b'origin'])
    try:
        require_local_observation_access(Request(scope))
    except HTTPException:
        await websocket.close(code=1008)
        return
    if not hasattr(websocket.app.state, 'twin_peers'):
        websocket.app.state.twin_peers = set()
    peers = websocket.app.state.twin_peers
    await websocket.accept()
    peers.add(id(websocket))
    revision = None
    try:
        while True:
            try:
                revision, messages = runtime.twin.events_since(revision)
            except LiveTwinGap:
                await websocket.close(code=1012)
                return
            for message in messages:
                await websocket.send_json(message)
            try:
                event = await asyncio.wait_for(websocket.receive(), timeout=0.1)
                if event['type'] == 'websocket.disconnect':
                    return
                # No client message authorizes physical work or changes stock.
            except asyncio.TimeoutError:
                pass
    except WebSocketDisconnect:
        pass
    finally:
        peers.discard(id(websocket))


@router.websocket('/ws/live-digital-twin')
async def live_digital_twin(websocket: WebSocket):
    await stream_live_twin(websocket, getattr(websocket.app.state, 'live_runtime', None))
