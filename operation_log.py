from uuid import uuid4

class OperationLogger:
    def __init__(self, store):
        self.store=store
        self.run_id=uuid4().hex
    def emit(self, agv_id, key, event_type, elapsed, message, **fields):
        self.store.record(event_id=f'{self.run_id}:{agv_id}:{key}:{event_type}',
            run_id=self.run_id, agv_id=agv_id,event_type=event_type,elapsed=elapsed,message=message,**fields)
