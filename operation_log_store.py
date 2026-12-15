import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

class OperationLogStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS operation_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
                timestamp TEXT NOT NULL, run_id TEXT NOT NULL, agv_id TEXT NOT NULL,
                event_type TEXT NOT NULL, current_node TEXT, target_node TEXT,
                product_type TEXT, shelf_id TEXT, source TEXT NOT NULL,
                message TEXT NOT NULL, elapsed REAL NOT NULL)''')
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db
    def record(self, *, event_id, run_id, agv_id, event_type, message, elapsed,
               current_node=None, target_node=None, product_type=None, shelf_id=None,
               source='simulation'):
        with closing(self.connect()) as db, db:
            db.execute('''INSERT INTO operation_logs(event_id,timestamp,run_id,agv_id,event_type,current_node,target_node,product_type,shelf_id,source,message,elapsed)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO NOTHING''',
                (event_id,datetime.now(timezone.utc).isoformat(),run_id,agv_id,event_type,current_node,target_node,product_type,shelf_id,source,message,round(elapsed,3)))
    def query(self, after_id=0, limit=200, agv_id=None, event_type=None, run_id=None):
        clauses=['id > ?']; args=[after_id]
        for key,value in [('agv_id',agv_id),('event_type',event_type),('run_id',run_id)]:
            if value is not None:
                clauses.append(key+' = ?'); args.append(value)
        with closing(self.connect()) as db:
            rows=[dict(r) for r in db.execute('SELECT * FROM operation_logs WHERE '+' AND '.join(clauses)+' ORDER BY id LIMIT ?',(*args,limit+1))]
        more=len(rows)>limit; rows=rows[:limit]
        return {'logs':rows,'next_after_id':rows[-1]['id'] if rows else after_id,'has_more':more}
