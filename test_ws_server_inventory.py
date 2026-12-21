"""Local-only AGV shelf inventory test. Does not control any robot."""

import argparse
import asyncio
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
import uvicorn

app = FastAPI(title="AGV inventory synchronization test")
START_DELAY = 1.0
STEP_SECONDS = 10.0

# Each list is indexed by the actual shelf slot index (0 through 3).
INITIAL_INVENTORY = {
    "SHELF_INPUT": ["Juice", "Milk", None, "Egg"],
    "SHELF_MILK": ["Milk", "Milk", None, None],
    "SHELF_TISSUE": ["Tissue", "Tissue", None, None],
    "SHELF_EGG": ["Egg", "Egg", None, None],
    "SHELF_JUICE": ["Juice", "Juice", None, None],
    "SHELF_CUSTOMER": ["Milk", "Tissue", "Egg", "Juice"],
}


def make_message(shelf_id: str, slot_index: int, product: Optional[str]):
    data = {
        "shelf_id": shelf_id,
        "slot_index": slot_index,
        "occupied": product is not None,
    }
    if product is not None:
        data["product_type"] = product
    return {"type": "shelf.inventory", "data": data}


async def send_slot(ws: WebSocket, shelf_id: str, slot_index: int,
                    product: Optional[str]):
    await ws.send_json(make_message(shelf_id, slot_index, product))
    print(f"[Inventory] {shelf_id} [{slot_index}] = {product or 'EMPTY'}",
          flush=True)


async def send_snapshot(ws: WebSocket, inventory):
    for shelf_id, slots in inventory.items():
        for slot_index, product in enumerate(slots):
            await send_slot(ws, shelf_id, slot_index, product)


@app.websocket("/ws/digital-twin")
async def digital_twin(ws: WebSocket):
    await ws.accept()
    print("[Server] Unreal connected. Starting fresh test scenario.",
          flush=True)
    # Each connection runs an independent, deterministic scenario.
    inventory = {shelf: list(slots)
                 for shelf, slots in INITIAL_INVENTORY.items()}

    async def update(shelf_id, slot_index, product):
        inventory[shelf_id][slot_index] = product
        await send_slot(ws, shelf_id, slot_index, product)

    try:
        await asyncio.sleep(START_DELAY)
        print("[TEST 1] Initial snapshot: 24 slots", flush=True)
        await send_snapshot(ws, inventory)

        await asyncio.sleep(STEP_SECONDS)
        print("[TEST 2] Duplicate snapshot: no duplicate products",
              flush=True)
        await send_snapshot(ws, inventory)

        await asyncio.sleep(STEP_SECONDS)
        print("[TEST 3] Customer milk removed", flush=True)
        await update("SHELF_CUSTOMER", 0, None)

        await asyncio.sleep(STEP_SECONDS)
        print("[TEST 4] Customer milk restored (inventory only)",
              flush=True)
        await update("SHELF_CUSTOMER", 0, "Milk")

        await asyncio.sleep(STEP_SECONDS)
        print("[TEST 5] Tissue arrives at input slot 2", flush=True)
        await update("SHELF_INPUT", 2, "Tissue")

        await asyncio.sleep(STEP_SECONDS)
        print("[TEST 6] Input slot 0 changes from Juice to Egg", flush=True)
        await update("SHELF_INPUT", 0, "Egg")

        print("[Server] All test messages sent. Holding connection.",
              flush=True)
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break

    except (WebSocketDisconnect, OSError):
        pass
    finally:
        print("[Server] Unreal disconnected.", flush=True)


@app.get("/")
def health():
    return {
        "status": "ok",
        "mode": "inventory_test_only",
        "websocket": "/ws/digital-twin",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--step-seconds", type=float, default=10.0)
    args = parser.parse_args()
    if args.step_seconds <= 0:
        parser.error("--step-seconds must be positive")
    STEP_SECONDS = args.step_seconds
    uvicorn.run(app, host="127.0.0.1", port=args.port)
