
import asyncio
import json
import math
import time
from pathlib import Path

from operation_log import OperationLogger
from operation_log_store import OperationLogStore
from operation_log_api import create_log_router

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect


app = FastAPI()

BASE_DIR = Path(__file__).resolve().parent
MAP_FILE = BASE_DIR / "warehouse_map.json"
STATE_FILE = BASE_DIR / "agv_test_progress.json"

LOG_STORE = OperationLogStore(BASE_DIR / "data" / "operation_logs.db")
app.include_router(create_log_router(LOG_STORE))

UPDATE_INTERVAL = 0.1
MOVE_SPEED = 0.1
CORNER_RADIUS = 0.018
FINAL_TURN_DURATION = 2.0

RESET_PROGRESS_ON_START = True

PRODUCT_DESTINATIONS = {p: "D06" for p in ("Milk", "Tissue", "Egg", "Juice")}
PRODUCT_SHELVES = {p: "SHELF_SORTED_" + p.upper() for p in PRODUCT_DESTINATIONS}
CHARGING_NODES = {"AGV_01": "D07", "AGV_02": "D08"}
UNSORTED_NODE = "D01"
SORTED_NODE = "D06"

PRODUCT_ORDER = ["Milk", "Tissue", "Egg", "Juice"]
FINAL_NODES = dict(zip(PRODUCT_ORDER, ["D02", "D03", "D04", "D05"]))
FINAL_SHELVES = {p: "SHELF_" + p.upper() for p in PRODUCT_ORDER}
TO_SORTED = ["N01", "J02", "J03", "J06", "N06", "D06"]
TO_UNSORTED = ["N06", "J06", "J03", "J02", "N01", "D01"]
route = ["D07", "N07", "J01", "N01", "D01"]
tasks = []
for i, product in enumerate(PRODUCT_ORDER):
    route.extend(TO_SORTED)
    tasks.extend([{"node": "D01", "action": "grab", "product_type": product},
                  {"node": "D06", "action": "place", "product_type": product,
                   "shelf_id": PRODUCT_SHELVES[product]}])
    if i < 3:
        route.extend(TO_UNSORTED)
route.extend(["N06", "J06", "J07", "N03", "N02", "J08", "N07", "D07"])
AGV_ROUTES = {"AGV_01": route}
AGV_TASKS = {"AGV_01": tasks}
# AGV_02 uses existing stock at D06, with a same product order.
# Each product is placed by AGV_01 before AGV_02 picks that type.
AGV_ROUTES["AGV_02"] = ["D08", "N08", "J05", "N06", "D06"]
AGV_TASKS["AGV_02"] = []
legs = {
    "Milk": ["N06", "J06", "J07", "N03", "N02", "D02"],
    "Tissue": ["N06", "J06", "J07", "N03", "D03"],
    "Egg": ["N06", "J05", "N08", "J04", "N05", "N04", "D04"],
    "Juice": ["N06", "J05", "N08", "J04", "N05", "D05"],
}
for i, p in enumerate(PRODUCT_ORDER):
    AGV_ROUTES["AGV_02"].extend(legs[p])
    AGV_TASKS["AGV_02"].extend([{"node": "D06", "action": "grab", "product_type": p},
                              {"node": FINAL_NODES[p], "action": "place", "product_type": p,
                               "shelf_id": FINAL_SHELVES[p]}])
    if i < 3:
        AGV_ROUTES["AGV_02"].extend(list(reversed(legs[p][:-1])) + ["D06"])
AGV_ROUTES["AGV_02"].extend(["N05", "J04", "N08", "D08"])
SHELF_SLOT_COUNT = 4
INITIAL_OCCUPIED_SLOTS = {shelf: [0, 1] for shelf in PRODUCT_SHELVES.values()}
INITIAL_OCCUPIED_SLOTS.update({shelf: [] for shelf in FINAL_SHELVES.values()})


# ============================================================
# 4. 창고 지도 로드
# ============================================================

def load_map():
    if not MAP_FILE.exists():
        raise FileNotFoundError(
            f"Map not found: {MAP_FILE}"
        )

    data = json.loads(
        MAP_FILE.read_text(encoding="utf-8")
    )

    if data.get("coordinate_unit") != "meter":
        raise ValueError(
            "Map coordinates must be in meters"
        )

    nodes = {
        node["id"]: (
            float(node["x"]),
            float(node["y"])
        )
        for node in data["nodes"]
    }

    edges = {}

    for edge in data["edges"]:
        a = edge["from"]
        b = edge["to"]

        if a not in nodes or b not in nodes:
            raise ValueError(
                f"Unknown node in edge {a}->{b}"
            )

        path = (
            [nodes[a]]
            + [
                (
                    float(point["x"]),
                    float(point["y"])
                )
                for point in edge.get("points", [])
            ]
            + [nodes[b]]
        )

        edges[(a, b)] = path
        edges[(b, a)] = list(reversed(path))

    return nodes, edges


# ============================================================
# 5. 거리 및 좌표 계산
# ============================================================

def distance(a, b):
    return math.hypot(
        b[0] - a[0],
        b[1] - a[1]
    )


def lerp(a, b, t):
    return (
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t
    )


# ============================================================
# 6. 코너 곡선 보간
# ============================================================

def rounded_polyline(points, radius):
    clean = [points[0]]

    for point in points[1:]:
        if distance(clean[-1], point) > 1e-8:
            clean.append(point)

    if len(clean) < 3 or radius <= 0:
        return clean

    result = [clean[0]]

    for i in range(1, len(clean) - 1):
        prev = clean[i - 1]
        corner = clean[i]
        nxt = clean[i + 1]

        len_in = distance(prev, corner)
        len_out = distance(corner, nxt)

        cut = min(
            radius,
            0.35 * len_in,
            0.35 * len_out
        )

        if cut <= 1e-8:
            result.append(corner)
            continue

        before = lerp(
            corner,
            prev,
            cut / len_in
        )

        after = lerp(
            corner,
            nxt,
            cut / len_out
        )

        result.append(before)

        for step in range(1, 9):
            t = step / 8
            omt = 1 - t

            result.append((
                omt * omt * before[0]
                + 2 * omt * t * corner[0]
                + t * t * after[0],

                omt * omt * before[1]
                + 2 * omt * t * corner[1]
                + t * t * after[1]
            ))

    result.append(clean[-1])

    return result


# ============================================================
# 7. 이동 경로 생성 및 노드 도착 지점 기록
# ============================================================

def build_route(route, edges):
    if len(route) < 2:
        raise ValueError(
            "Each AGV route must contain at least two nodes"
        )

    pieces = []
    arrivals = [
        {
            "node": route[0],
            "distance": 0.0,
            "route_index": 0,
        }
    ]

    total = 0.0

    for route_index, (a, b) in enumerate(
        zip(route, route[1:]),
        start=1
    ):
        if (a, b) not in edges:
            raise ValueError(
                f"Nonexistent map edge in route: {a} -> {b}"
            )

        points = rounded_polyline(
            edges[(a, b)],
            CORNER_RADIUS
        )

        for p, q in zip(points, points[1:]):
            length = distance(p, q)

            if length <= 1e-8:
                continue

            pieces.append({
                "a": p,
                "b": q,
                "length": length,
                "node": a,
                "target_node": b,
                "start_distance": total,
            })

            total += length

        arrivals.append({
            "node": b,
            "distance": total,
            "route_index": route_index,
        })

    if not pieces:
        raise ValueError(
            "Route has zero length"
        )

    return {
        "pieces": pieces,
        "arrivals": arrivals,
        "total_distance": total,
        "duration": total / MOVE_SPEED,
    }


# ============================================================
# 8. 지도 및 경로 초기화
# ============================================================

NODES, EDGES = load_map()

ROUTE_DATA = {
    agv_id: build_route(route, EDGES)
    for agv_id, route in AGV_ROUTES.items()
}

MAX_DURATION = max(
    route_data["duration"]
    for route_data in ROUTE_DATA.values()
) + FINAL_TURN_DURATION


# ============================================================
# 9. 작업 노드 유효성 검사
# ============================================================

def validate_tasks():
    for agv_id, tasks in AGV_TASKS.items():
        if agv_id not in AGV_ROUTES:
            raise ValueError(
                f"Unknown AGV in tasks: {agv_id}"
            )

        route = AGV_ROUTES[agv_id]
        search_start = 0

        for task in tasks:
            node = task["node"]

            try:
                route_index = route.index(
                    node,
                    search_start
                )
            except ValueError:
                raise ValueError(
                    f"{agv_id}: task node {node} "
                    f"not found in remaining route"
                )

            task["route_index"] = route_index

            # 다음 작업은 현재 작업 이후의 경로에서 검색
            search_start = route_index + 1


validate_tasks()


# ============================================================
# 10. 진행 상태 로드 및 저장
# ============================================================

def load_progress():
    if (
        RESET_PROGRESS_ON_START
        or not STATE_FILE.exists()
    ):
        return 0.0

    try:
        data = json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )

        elapsed = float(
            data.get("elapsed", 0)
        )

        if not math.isfinite(elapsed):
            return 0.0

        return min(
            max(elapsed, 0.0),
            MAX_DURATION
        )

    except (
        OSError,
        ValueError,
        TypeError,
        json.JSONDecodeError
    ):
        return 0.0


def save_progress(elapsed):
    temp = STATE_FILE.with_suffix(".tmp")

    temp.write_text(
        json.dumps(
            {"elapsed": round(elapsed, 3)},
            indent=2
        ),
        encoding="utf-8"
    )

    temp.replace(STATE_FILE)


# ============================================================
# 11. 현재 이동 거리
# ============================================================

def get_traveled_distance(agv_id, elapsed):
    route_data = ROUTE_DATA[agv_id]

    traveled = max(0.0, local_elapsed(agv_id, elapsed)) * MOVE_SPEED

    return min(
        traveled,
        route_data["total_distance"]
    )


# ============================================================
# 12. AGV 상태 계산
# ============================================================

def get_agv_state(agv_id, elapsed):
    route = AGV_ROUTES[agv_id]
    route_data = ROUTE_DATA[agv_id]

    pieces = route_data["pieces"]
    duration = route_data["duration"]
    is_waiting = any(start <= elapsed < end for start, end, _ in WAITS.get(agv_id, []))
    elapsed = local_elapsed(agv_id, elapsed)

    arrived = elapsed >= duration
    finished = elapsed >= duration + FINAL_TURN_DURATION

    traveled = min(max(0.0, elapsed) * MOVE_SPEED, route_data["total_distance"])

    piece = pieces[-1]

    if not arrived:
        for candidate in pieces:
            end_distance = (
                candidate["start_distance"]
                + candidate["length"]
            )

            if traveled < end_distance:
                piece = candidate
                break

    alpha = (
        traveled - piece["start_distance"]
    ) / piece["length"]

    alpha = min(
        1.0,
        max(0.0, alpha)
    )

    x, y = lerp(
        piece["a"],
        piece["b"],
        alpha
    )

    yaw = math.degrees(
        math.atan2(
            piece["b"][1] - piece["a"][1],
            piece["b"][0] - piece["a"][0]
        )
    ) % 360

    # 충전구역 도착 후 위치를 유지하며 180도 회전
    if arrived:
        turn_alpha = min(1.0, max(0.0,
            (elapsed - duration) / FINAL_TURN_DURATION))
        yaw = (yaw + 180.0 * turn_alpha) % 360.0

    return {
        "agv_id": agv_id,
        "mode": "external",
        "status": (
            "idle" if finished or is_waiting else "moving"
        ),
        "current_node": (
            route[-1]
            if arrived
            else piece["node"]
        ),
        "battery": 90,
        "x": round(x, 4),
        "y": round(y, 4),
        "yaw": round(yaw, 2),
    }


# ============================================================
# 13. 노드 도착 여부 판단
# ============================================================

WAITS = {"AGV_01": [], "AGV_02": []}

def local_elapsed(agv_id, elapsed):
    return elapsed - sum(max(0.0, min(elapsed, end) - start)
                         for start, end, _ in WAITS[agv_id])

def configure_schedule():
    global MAX_DURATION
    # Fixed test schedule, not a live collision avoidance controller.
    # Sample centre-to-centre distance every 0.1 s.
    clearance = 0.12
    r1, r2 = ROUTE_DATA["AGV_01"], ROUTE_DATA["AGV_02"]
    a1 = [r1["arrivals"][t["route_index"]]["distance"] / MOVE_SPEED
          for t in AGV_TASKS["AGV_01"] if t["action"] == "place"]
    a2 = [r2["arrivals"][t["route_index"]]["distance"] / MOVE_SPEED
          for t in AGV_TASKS["AGV_02"]]
    from functools import lru_cache
    @lru_cache(maxsize=None)
    def raw_xy(agv, tick):
        traveled = min(tick / 10 * MOVE_SPEED, ROUTE_DATA[agv]["total_distance"])
        pieces = ROUTE_DATA[agv]["pieces"]
        piece = next((p for p in pieces if traveled < p["start_distance"] + p["length"]), pieces[-1])
        return lerp(piece["a"], piece["b"], min(1, max(0, (traveled-piece["start_distance"])/piece["length"])))
    def safe(start, end):
        return all(distance(raw_xy("AGV_01", k), raw_xy("AGV_02", round(local_elapsed("AGV_02", k/10)*10))) >= clearance
                   for k in range(math.floor(start * 10), math.ceil(end * 10) + 1))
    # Backtrack over waits at charging point and final delivery points.
    def search(i, previous, delay):
        if i == 4:
            return safe(previous + delay, max(r1["duration"], r2["duration"] + delay) + 2)
        grab, place = a2[2*i:2*i+2]
        earliest = max(0, math.ceil((a1[i] + 1 - grab - delay) * 10))
        for ticks in range(earliest, 2401, 5):
            wait = ticks / 10
            start = previous + delay
            if wait:
                WAITS["AGV_02"].append((start, start + wait, previous))
            if safe(start, place + delay + wait) and search(i+1, place, delay+wait):
                return True
            if wait:
                WAITS["AGV_02"].pop()
        return False
    if not search(0, 0, 0):
        raise RuntimeError("No safe test schedule found")
    MAX_DURATION = max(r1["duration"], r2["duration"] + sum(e-s for s,e,_ in WAITS["AGV_02"])) + FINAL_TURN_DURATION

configure_schedule()


def has_reached_task_node(
    agv_id,
    task,
    elapsed
):
    route_data = ROUTE_DATA[agv_id]

    traveled = get_traveled_distance(
        agv_id,
        elapsed
    )

    target_index = task["route_index"]

    arrival = route_data["arrivals"][target_index]

    return (
        arrival["node"] == task["node"]
        and traveled + 1e-6 >= arrival["distance"]
    )


# ============================================================
# 14. 작업 이벤트 메시지 생성
# ============================================================

def make_action_message(
    agv_id,
    action,
    product_type=None,
    shelf_id=None,
    slot_index=None
):
    data = {
        "agv_id": agv_id,
        "action": action,
        "result": "success",
    }

    if action == "grab":
        data["product_type"] = product_type

    elif action == "place":
        data["shelf_id"] = shelf_id
        data["slot_index"] = slot_index

    return {
        "type": "robot.action",
        "schema_version": "1.0",
        "data": data,
    }


# ============================================================
# 15. 선반 빈 슬롯 검색
# ============================================================

def find_empty_slot(occupied_slots, shelf_id):
    occupied = occupied_slots.setdefault(
        shelf_id,
        set()
    )

    for slot_index in range(SHELF_SLOT_COUNT):
        if slot_index not in occupied:
            return slot_index

    return None


# ============================================================
# 16. 작업 이벤트 처리
# ============================================================

async def process_agv_tasks(
    websocket,
    agv_id,
    elapsed,
    task_progress,
    occupied_slots,
    logger
):
    tasks = AGV_TASKS.get(agv_id, [])

    current_index = task_progress[agv_id]

    if current_index >= len(tasks):
        return

    task = tasks[current_index]

    if not has_reached_task_node(
        agv_id,
        task,
        elapsed
    ):
        return

    action = task["action"]
    node = task["node"]

    product = task.get("product_type") or next((p for p, shelf in PRODUCT_SHELVES.items() if shelf == task.get("shelf_id")), None)
    fields = dict(current_node=node, product_type=product, shelf_id=task.get("shelf_id"))
    logger.emit(agv_id, f"task:{current_index}", "ACTION", elapsed, f"{action} 시작", **fields)

    if action == "grab":
        message = make_action_message(
            agv_id,
            "grab",
            product_type=task["product_type"]
        )

        await websocket.send_text(
            json.dumps(message)
        )

        logger.emit(agv_id, f"task:{current_index}", "PICK_SUCCESS", elapsed, f"{product} 집기 성공 (시뮬레이션)", **fields)

        print(
            f"[Server] {agv_id} grab event sent "
            f"at {node}",
            flush=True
        )

    elif action == "place":
        shelf_id = task["shelf_id"]

        slot_index = find_empty_slot(
            occupied_slots,
            shelf_id
        )

        if slot_index is None:
            print(
                f"[Server] No empty slot: {shelf_id}",
                flush=True
            )

            logger.emit(agv_id, f"task:{current_index}", "PLACE_FAILED", elapsed, "빈 슬롯 없음", **fields)
            task_progress[agv_id] += 1
            return

        message = make_action_message(
            agv_id,
            "place",
            shelf_id=shelf_id,
            slot_index=slot_index
        )

        await websocket.send_text(
            json.dumps(message)
        )

        occupied_slots[shelf_id].add(
            slot_index
        )

        logger.emit(agv_id, f"task:{current_index}", "PLACE_SUCCESS", elapsed, f"{product} 적재 성공 (시뮬레이션)", **fields)

        print(
            f"[Server] {agv_id} place event sent "
            f"at {node}: "
            f"{shelf_id}, slot={slot_index}",
            flush=True
        )

    else:
        raise ValueError(
            f"Unsupported action: {action}"
        )

    task_progress[agv_id] += 1


# ============================================================
# 17. WebSocket 통신
# ============================================================

@app.websocket("/ws/digital-twin")
async def digital_twin_socket(websocket: WebSocket):
    await websocket.accept()

    elapsed_start = load_progress()
    clock_start = time.monotonic()

    last_saved = -1.0
    logger = OperationLogger(LOG_STORE)
    next_arrival = {agv_id: 0 for agv_id in AGV_ROUTES}
    turn_logged = set()
    pending_departures = []

    # AGV별 다음 작업 인덱스
    task_progress = {
        agv_id: 0
        for agv_id in AGV_ROUTES
    }

    # 선반별 점유 슬롯
    occupied_slots = {
        shelf_id: set(slot_indices)
        for shelf_id, slot_indices
        in INITIAL_OCCUPIED_SLOTS.items()
    }

    print(
        f"[Server] Unreal connected; "
        f"resume={elapsed_start:.2f}s",
        flush=True
    )

    try:
        while True:
            elapsed = min(
                elapsed_start
                + (time.monotonic() - clock_start),
                MAX_DURATION
            )

            # --------------------------------------------
            # 1. AGV 위치 및 상태 전송
            # --------------------------------------------

            for agv_id in AGV_ROUTES:
                message = {
                    "type": "robot.state",
                    "schema_version": "1.0",
                    "data": get_agv_state(
                        agv_id,
                        elapsed
                    ),
                }

                await websocket.send_text(
                    json.dumps(message)
                )

            # Record each route occurrence once, including repeated node visits.
            pending_departures.clear()
            for agv_id, route_data in ROUTE_DATA.items():
                arrivals = route_data["arrivals"]
                traveled = get_traveled_distance(agv_id, elapsed)
                while next_arrival[agv_id] < len(arrivals):
                    i = next_arrival[agv_id]
                    item = arrivals[i]
                    if item["distance"] > traveled + 1e-6:
                        break
                    node = item["node"]
                    if i > 0:
                        logger.emit(agv_id, f"route:{i}", "ARRIVAL", elapsed, f"{node} 도착", current_node=node)
                    if i + 1 < len(arrivals):
                        pending_departures.append((agv_id, i, node, arrivals[i+1]["node"]))
                    next_arrival[agv_id] += 1

            # --------------------------------------------
            # 2. 노드 도착 기반 작업 이벤트 처리
            # --------------------------------------------

            for agv_id in AGV_ROUTES:
                await process_agv_tasks(
                    websocket,
                    agv_id,
                    elapsed,
                    task_progress,
                    occupied_slots,
                    logger
                )

            for agv_id, i, node, target in pending_departures:
                if node.startswith("D"):
                    logger.emit(agv_id, f"route:{i}", "DEPARTURE", elapsed, f"{node} 출발", current_node=node, target_node=target)
                logger.emit(agv_id, f"route:{i}", "MOVE", elapsed, f"{node} → {target} 이동", current_node=node, target_node=target)
            for agv_id, route_data in ROUTE_DATA.items():
                if local_elapsed(agv_id, elapsed) >= route_data["duration"] and agv_id not in turn_logged:
                    logger.emit(agv_id, "final-turn", "ACTION", elapsed, "충전구역 180도 회전", current_node=CHARGING_NODES[agv_id])
                    turn_logged.add(agv_id)

            # --------------------------------------------
            # 3. 진행 상태 저장
            # --------------------------------------------

            if elapsed - last_saved >= 1.0:
                save_progress(elapsed)
                last_saved = elapsed

            await asyncio.sleep(
                UPDATE_INTERVAL
            )

    except (
        WebSocketDisconnect,
        RuntimeError,
        OSError
    ) as exc:
        print(
            f"[Server] Unreal disconnected: {exc}",
            flush=True
        )

    finally:
        elapsed = min(
            elapsed_start
            + (time.monotonic() - clock_start),
            MAX_DURATION
        )

        save_progress(elapsed)


# ============================================================
# 18. 서버 실행
# ============================================================

if __name__ == "__main__":
    print("\n[Server] AGV routes")

    for agv_id, route_data in ROUTE_DATA.items():
        route_text = " -> ".join(
            AGV_ROUTES[agv_id]
        )

        print(
            f"[Server] {agv_id}: "
            f"{route_text} "
            f"({route_data['duration']:.1f}s)"
        )

    print("\n[Server] AGV tasks")

    for agv_id, tasks in AGV_TASKS.items():
        for task in tasks:
            print(
                f"[Server] {agv_id}: "
                f"{task['node']} -> "
                f"{task['action']}"
            )

    print()

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8000
    )
