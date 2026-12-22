"""Replay timed V3 map paths over a local display-only socket. No MQTT connection."""
import bisect
import json
import math
import time

from server.editor_stream import EXAMPLES, IDS, MAP, PROJECTION, robot_frame, v3_mapping


def _point(n):
    return n['x'] * 1000, n['y'] * 1000


def _edges():
    nodes = {n['id']: _point(n) for n in PROJECTION['nodes']}
    edges = {}
    for edge in PROJECTION['edges']:
        a, b = edge['from'], edge['to']
        path = [nodes[a], *map(_point, edge['points']), nodes[b]]
        edges[a, b] = path
        edges[b, a] = path[::-1]
    return edges


def _pose(path, fraction):
    lengths = [math.dist(p, q) for p, q in zip(path, path[1:])]
    remaining = sum(lengths) * fraction
    for (x, y), (u, v), length in zip(path, path[1:], lengths):
        if length and remaining <= length + 1e-6:
            return dict(x=x + (u-x) * remaining/length, y=y + (v-y) * remaining/length,
                        th=math.degrees(math.atan2(v-y, u-x)))
        remaining -= length
    raise ValueError('invalid replay segment')


class Replay:
    def __init__(self):
        self.data = json.loads((EXAMPLES / 'editor_routes.json').read_bytes())
        self.mapping = v3_mapping()
        self.edges = _edges()
        self.started = None
        self.last_client = time.monotonic()

    def _row(self, name, t):
        spec = self.data[name]
        track = spec['track']
        i = bisect.bisect_right([p[0] for p in track], t) - 1
        start, a = track[i]
        end, b = track[i+1]
        pos = (_pose(self.edges[a, b], (t-start)/(end-start)) if a != b
               else _pose(self.edges[track[i-1][1], a], 1))
        wait = next((w for w in spec.get('waits', []) if w[0] <= t < w[1]), None)
        status = 'WAITING' if wait else 'DOCKED' if a == b else 'MOVING'
        state = dict(map_id=MAP, status=status, last_node=a, pose=pos,
                     battery=None if name == 'AGV_02' else .84)
        loss = next((t-lo for lo, hi in spec['outages'] if lo <= t < hi), None)
        sensor = next((dict(received_at=t, distance=d) for lo, hi, d in spec['range_cm']
                       if lo <= t < hi), None)
        snap = dict(connected=True, ready=True, received_at=t-(loss or 0),
                    observation=dict(state=state, state_received_live=loss is None))
        row = robot_frame(name, snap, self.mapping, t, sensor)
        # These are recorded simulation claims, independent of the vehicle's signal.
        row['held'] = [a] if a == b else [a, b]
        if loss is not None:
            # The recorded observer keeps both claims until the vehicle returns.
            row['held'] = list(spec['outage_claims'])
        if name == 'AGV_01' and 11.6 <= t < 12.2:
            row['held'].insert(0, 'J02')
        if loss is None:
            for j in range(i+1, min(i+6, len(track))):
                if track[j][1] != track[j-1][1]:
                    row['plan'].append(track[j][1])
        if wait and loss is None:
            row.update(waiting_for=wait[2], reason=wait[3])
        return row

    def frame(self, elapsed):
        duration = self.data['duration']
        t = elapsed % duration
        return dict(mode='REPLAY', map_id=MAP, elapsed=t, duration=duration,
                    robots=[self._row(name, t) for name in IDS])

    def sample(self):
        self.last_client = time.monotonic()
        if self.started is None:
            self.started = self.last_client
        return self.frame(self.last_client - self.started)


def main():
    import argparse
    import asyncio
    import uvicorn
    from fastapi import FastAPI
    from server.twin_websocket import router

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18765)
    args = parser.parse_args()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    replay = app.state.editor_replay = Replay()
    config = uvicorn.Config(app, host='127.0.0.1', port=args.port, log_level='warning',
                            proxy_headers=False, ws_max_size=4096, ws_per_message_deflate=False)
    server = uvicorn.Server(config)

    async def run():
        async def idle_monitor():
            while not server.should_exit:
                await asyncio.sleep(2)
                if time.monotonic() - replay.last_client > (45 if replay.started else 240):
                    server.should_exit = True
        task = asyncio.create_task(idle_monitor())
        try:
            await server.serve()
        finally:
            task.cancel()

    asyncio.run(run())


if __name__ == '__main__':
    main()
