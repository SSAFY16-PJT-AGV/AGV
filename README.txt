Run: python test_ws_server_with_logs.py
Dependencies: Python 3.10+, fastapi, uvicorn[standard]
WebSocket: ws://127.0.0.1:8000/ws/digital-twin
GET /logs?after_id=0&limit=200&agv_id=AGV_01&event_type=MOVE&run_id=...
All filters optional. Response: logs, next_after_id, has_more. IDs ascending.
Keep a separate cursor per filter, or fetch all and filter locally.
Each WebSocket connection starts a separate simulation run with a unique run_id.
Use one Unreal WebSocket client. Default reset-on-connect behavior unchanged.
Timestamps UTC; elapsed is simulation seconds at observation. Success is simulated,
not physical or Unreal acknowledgement. SQLite persists across runs.
MOVE is per edge; ARRIVAL per reached node; DEPARTURE from D nodes only.
