"""Adapted from the team's AGV-Logistics operation_log_api.py (a80de5a)."""
from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse


def create_log_router(get_live_runtime):
    router = APIRouter()

    @router.get('/logs')
    def logs(request: Request, after_id: int = Query(0, ge=0, le=2**63 - 1),
             limit: int = Query(200, ge=1, le=1000), agv_id: str | None = None,
             event_type: str | None = None, run_id: str | None = None):
        store = get_live_runtime(request).operation_logs
        return JSONResponse(store.query(after_id, limit, agv_id, event_type, run_id),
                            headers={'Cache-Control': 'no-store'})

    return router
