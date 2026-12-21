"""Digital twin integration test only. No MQTT or physical robot commands."""

import argparse
import asyncio
import heapq
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect

app = FastAPI(title="AGV digital twin inventory and logistics test")
MAP_PATH = Path(__file__).resolve().with_name("warehouse_map.json")
SPEED = 0.20  # meter/s in simulation
INTERVAL = 0.10
WORK_WAIT = 0.8
START_WAIT = 1.0
TURN_TIME = 0.6
MIRROR_ACTIONS = False
PRODUCTS = ("Milk", "Tissue", "Egg", "Juice")
NODES_BY_SHELF = {"SHELF_INPUT": "D01", "SHELF_CUSTOMER": "D06",
                  **{f"SHELF_{p.upper()}": f"D{i:02d}" for i, p in enumerate(PRODUCTS, 2)}}
CHARGING = {"AGV_01": "D07", "AGV_02": "D08"}
INITIAL = {"SHELF_INPUT": ["Juice", "Milk", "Egg", "Tissue"],
           **{f"SHELF_{p.upper()}": [p, p, None, None] for p in PRODUCTS},
           "SHELF_CUSTOMER": list(PRODUCTS)}
LOGS = []
ACTIVE = False


def distance(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


def lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def heading(a, b):
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 360


def rounded(points):
    """Match the former test server's local quadratic corner rounding."""
    clean = [points[0]]
    for point in points[1:]:
        if distance(clean[-1], point) > 1e-8:
            clean.append(point)
    if len(clean) < 3:
        return clean
    out = [clean[0]]
    for a, b, c in zip(clean, clean[1:], clean[2:]):
        cut = min(0.018, 0.35 * distance(a, b), 0.35 * distance(b, c))
        before = lerp(b, a, cut / distance(a, b))
        after = lerp(b, c, cut / distance(b, c))
        out.append(before)
        for n in range(1, 9):
            t = n / 8
            out.append(tuple((1-t)**2 * before[i] + 2*(1-t)*t*b[i] + t*t*after[i]
                             for i in range(2)))
    out.append(clean[-1])
    return out


def load_map(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if data.get("coordinate_unit") != "meter":
        raise ValueError("warehouse_map.json must use meter coordinates")
    nodes = {n["id"]: (float(n["x"]), float(n["y"])) for n in data["nodes"]}
    graph = {n: {} for n in nodes}
    for edge in data["edges"]:
        a, b = edge["from"], edge["to"]
        points = rounded([nodes[a]] +
                         [(float(p["x"]), float(p["y"])) for p in edge.get("points", [])] +
                         [nodes[b]])
        graph[a][b] = points
        graph[b][a] = list(reversed(points))
    required = set(NODES_BY_SHELF.values()) | set(CHARGING.values()) | {"N07", "N08"}
    if not required.issubset(nodes):
        raise ValueError(f"Missing map nodes: {required - nodes.keys()}")
    return nodes, graph


def shortest_path(graph, start, goal):
    queue = [(0.0, start, [start])]
    best = {}
    while queue:
        cost, node, route = heapq.heappop(queue)
        if node in best:
            continue
        best[node] = cost
        if node == goal:
            return route
        for nxt, points in graph[node].items():
            if nxt not in best:
                length = sum(distance(p, q) for p, q in zip(points, points[1:]))
                heapq.heappush(queue, (cost + length, nxt, route + [nxt]))
    raise ValueError(f"No route from {start} to {goal}")


class Scenario:
    def __init__(self, ws, nodes, graph):
        self.ws, self.nodes, self.graph = ws, nodes, graph
        self.run_id = uuid4().hex
        self.start = time.monotonic()
        self.stock = {key: list(value) for key, value in INITIAL.items()}
        self.held = {agv: None for agv in CHARGING}
        self.poses = {}
        for agv, node in CHARGING.items():
            x, y = nodes[node]
            access = "N" + node[1:]
            self.poses[agv] = dict(agv_id=agv, mode="external", status="idle",
                                   current_node=node, battery=90, x=x, y=y,
                                   yaw=heading(nodes[node], nodes[access]))

    def log(self, agv, event, node, message, target=None, product=None, shelf=None):
        idx = len(LOGS) + 1
        LOGS.append(dict(id=idx, event_id=f"{self.run_id}:{idx}",
                         timestamp=datetime.now(timezone.utc).isoformat(),
                         run_id=self.run_id, agv_id=agv, event_type=event,
                         current_node=node, target_node=target, product_type=product,
                         shelf_id=shelf, source="simulation", message=message,
                         elapsed=round(time.monotonic()-self.start, 3)))
        print(f"[{event}] {agv} {node}: {message}", flush=True)

    async def send(self, kind, data):
        await self.ws.send_json(dict(type=kind, schema_version="1.0", data=data))

    async def states(self):
        for pose in self.poses.values():
            await self.send("robot.state", dict(pose))

    async def wait(self, duration):
        steps = max(1, math.ceil(duration / INTERVAL))
        for _ in range(steps):
            await self.states()
            await asyncio.sleep(duration / steps)

    async def slot(self, shelf, index):
        product = self.stock[shelf][index]
        msg = dict(shelf_id=shelf, slot_index=index, occupied=product is not None)
        if product is not None:
            msg["product_type"] = product
        await self.send("shelf.inventory", msg)

    async def snapshot(self):
        for shelf, products in self.stock.items():
            for index in range(len(products)):
                await self.slot(shelf, index)

    async def turn(self, agv, yaw):
        pose = self.poses[agv]
        initial = pose["yaw"]
        delta = (yaw - initial + 180) % 360 - 180
        if abs(delta) < 0.1:
            return
        steps = max(1, math.ceil(TURN_TIME / INTERVAL))
        for i in range(1, steps + 1):
            pose["yaw"] = (initial + delta * i / steps) % 360
            await self.states()
            await asyncio.sleep(TURN_TIME / steps)

    async def move(self, agv, goal):
        pose = self.poses[agv]
        start = pose["current_node"]
        route = shortest_path(self.graph, start, goal)
        for a, b in zip(route, route[1:]):
            points = self.graph[a][b]
            pose["status"] = "moving"
            await self.turn(agv, heading(points[0], points[1]))
            if a.startswith("D"):
                self.log(agv, "DEPARTURE", a, f"{a} 출발", target=b)
            self.log(agv, "MOVE", a, f"{a} → {b} 이동", target=b)
            lengths = [distance(p, q) for p, q in zip(points, points[1:])]
            total = sum(lengths)
            duration = total / SPEED
            steps = max(1, math.ceil(duration / INTERVAL))
            for step in range(1, steps+1):
                remaining = total * step / steps
                for i, length in enumerate(lengths):
                    if length <= 1e-9:
                        continue
                    if remaining <= length or i == len(lengths)-1:
                        p, q = points[i:i+2]
                        x, y = lerp(p, q, min(1.0, remaining / length))
                        pose.update(x=round(x, 6), y=round(y, 6), yaw=heading(p, q))
                        break
                    remaining -= length
                await self.states()
                await asyncio.sleep(duration / steps)
            pose.update(x=self.nodes[b][0], y=self.nodes[b][1], current_node=b)
            self.log(agv, "ARRIVAL", b, f"{b} 도착")
        pose["status"] = "idle"
        await self.wait(WORK_WAIT)

    async def grab(self, agv, shelf, index, product):
        node = NODES_BY_SHELF[shelf]
        assert self.poses[agv]["current_node"] == node
        assert self.held[agv] is None and self.stock[shelf][index] == product
        self.log(agv, "ACTION", node, f"{product} 집기 시작", product=product, shelf=shelf)
        # IMPORTANT: action before inventory update.
        await self.send("robot.action", dict(agv_id=agv, action="grab", result="success",
                                             shelf_id=shelf, slot_index=index, product_type=product))
        self.held[agv] = product
        self.stock[shelf][index] = None
        await self.wait(WORK_WAIT)
        if MIRROR_ACTIONS:
            await self.slot(shelf, index)
        self.log(agv, "PICK_SUCCESS", node, f"{product} 집기 성공 (시뮬레이션)",
                 product=product, shelf=shelf)

    async def place(self, agv, shelf, index, product):
        node = NODES_BY_SHELF[shelf]
        assert self.poses[agv]["current_node"] == node
        assert self.held[agv] == product and self.stock[shelf][index] is None
        self.log(agv, "ACTION", node, f"{product} 적재 시작", product=product, shelf=shelf)
        # IMPORTANT: action before inventory update.
        await self.send("robot.action", dict(agv_id=agv, action="place", result="success",
                                             shelf_id=shelf, slot_index=index, product_type=product))
        self.stock[shelf][index] = product
        self.held[agv] = None
        await self.wait(WORK_WAIT)
        if MIRROR_ACTIONS:
            await self.slot(shelf, index)
        self.log(agv, "PLACE_SUCCESS", node, f"{product} 적재 성공 (시뮬레이션)",
                 product=product, shelf=shelf)

    async def park(self, agv):
        node = CHARGING[agv]
        await self.move(agv, node)
        self.log(agv, "ACTION", node, "충전구역에서 맵 방향 회전")
        await self.turn(agv, heading(self.nodes[node], self.nodes["N" + node[1:]]))
        await self.states()

    async def run(self):
        await self.wait(START_WAIT)
        await self.snapshot()
        print("[TEST 1] Initial inventory: 16 products in 24 slots", flush=True)
        await self.wait(WORK_WAIT)

        print("[TEST 2] AGV_01: input -> storage (four products)", flush=True)
        for product in PRODUCTS:
            target = f"SHELF_{product.upper()}"
            index = self.stock["SHELF_INPUT"].index(product)
            await self.move("AGV_01", "D01")
            await self.grab("AGV_01", "SHELF_INPUT", index, product)
            await self.move("AGV_01", NODES_BY_SHELF[target])
            await self.place("AGV_01", target, 2, product)
        await self.park("AGV_01")

        print("[TEST 3] AGV_02: storage -> customer replenishment", flush=True)
        for index, product in enumerate(PRODUCTS):
            # Simulated customer removal observed by the camera.
            assert self.stock["SHELF_CUSTOMER"][index] == product
            self.stock["SHELF_CUSTOMER"][index] = None
            await self.slot("SHELF_CUSTOMER", index)
            print(f"[CUSTOMER] Removed {product} from slot {index}", flush=True)
            await self.wait(WORK_WAIT)
            source = f"SHELF_{product.upper()}"
            await self.move("AGV_02", NODES_BY_SHELF[source])
            # Deliberately pick the just-stocked slot 2, not nearest slot 0/1.
            await self.grab("AGV_02", source, 2, product)
            await self.move("AGV_02", "D06")
            await self.place("AGV_02", "SHELF_CUSTOMER", index, product)
        await self.park("AGV_02")

        assert self.stock["SHELF_INPUT"] == [None] * 4
        assert self.stock["SHELF_CUSTOMER"] == list(PRODUCTS)
        assert all(self.stock[f"SHELF_{p.upper()}"] == [p, p, None, None] for p in PRODUCTS)
        assert all(p is None for p in self.held.values())
        print("[DONE] 8 grabs, 8 placements, 4 customer removals; both parked.", flush=True)
        print("[DONE] Final server inventory:", self.stock, flush=True)
        await self.send("test.complete", {"inventory": self.stock, "held": self.held})


@app.websocket("/ws/digital-twin")
async def digital_twin(ws: WebSocket):
    global ACTIVE
    if ACTIVE:
        await ws.close(code=1008)
        return
    ACTIVE = True
    try:
        nodes, graph = load_map(MAP_PATH)
        await ws.accept()
        scenario = Scenario(ws, nodes, graph)
        print("[Server] Unreal connected; starting fresh scenario.", flush=True)
        await scenario.run()
        # Keep both idle robot states fresh on the connected twin.
        while True:
            await scenario.wait(INTERVAL)
    except (WebSocketDisconnect, OSError, RuntimeError) as exc:
        print(f"[Server] Connection ended: {exc}", flush=True)
    finally:
        ACTIVE = False
        print("[Server] Test connection ended. Restart PIE to repeat.", flush=True)


@app.get("/")
def health():
    return {"status": "ok", "mode": "inventory_logistics_test_only"}


@app.get("/logs")
async def logs(after_id: int = 0, limit: int = Query(200, ge=1, le=1000),
               agv_id: str = "", event_type: str = ""):
    matches = [r for r in LOGS if r["id"] > after_id
               and (not agv_id or r["agv_id"] == agv_id)
               and (not event_type or r["event_type"] == event_type)]
    rows = matches[:limit]
    return {"logs": rows, "next_after_id": rows[-1]["id"] if rows else after_id,
            "has_more": len(matches) > len(rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map", type=Path, default=MAP_PATH)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--speed", type=float, default=SPEED)
    parser.add_argument("--mirror-actions", action="store_true",
                        help="Send redundant slot updates after each action")
    args = parser.parse_args()
    if not math.isfinite(args.speed) or args.speed <= 0:
        parser.error("--speed must be positive")
    MAP_PATH, SPEED = args.map, args.speed
    MIRROR_ACTIONS = args.mirror_actions
    nodes, graph = load_map(MAP_PATH)
    # Validate every necessary route before opening the server.
    for node in NODES_BY_SHELF.values():
        shortest_path(graph, "D07", node)
    print(f"[Server] Map: {MAP_PATH}; speed={SPEED} m/s", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port)
