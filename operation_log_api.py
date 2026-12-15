from fastapi import APIRouter, Query

def create_log_router(store):
    router=APIRouter()
    @router.get('/logs')
    def logs(after_id: int=Query(0,ge=0), limit: int=Query(200,ge=1,le=1000),
             agv_id: str|None=None, event_type: str|None=None, run_id: str|None=None):
        return store.query(after_id,limit,agv_id,event_type,run_id)
    return router
