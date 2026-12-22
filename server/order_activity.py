"""Local team-shelf history. This read path cannot dispatch orders."""
import json

from server.team_shelf_persistent_orders import TeamShelfPersistentOrders


def summarize(order, slots, actions, verified):
    state, rid = order['status'], order['request_id']
    row = dict(order, quantity=1, changes=[], hold=None, actions=[
        dict(phase=p, state=s, action_id=aid) for p,s,aid in actions])
    if not verified or state == 'unknown' or (slots and slots[4] == 'unknown'):
        row.update(status='unknown', hold='월드 연결과 동작 결과 확인 필요' if not verified else
                   '동작 결과 미확인 · 재발행 보류')
        return row
    if state == 'failed':
        row['hold'] = order.get('error') or '작업 실패 · 주문 기록 확인 필요'
        return row
    if slots is None and not actions and state in ('queued','dispatching'):
        row['hold'] = '배정 대기'
        return row
    completed = [p for p,s,_ in actions if s == 'applied']
    if (not slots or slots[:2] != (rid,order['product_id']) or
            [a[0] for a in actions] not in ([],['pick'],['pick','place']) or
            completed not in ([],['pick'],['pick','place']) or
            (state == 'completed' and (completed != ['pick','place'] or slots[4] != 'completed'))):
        row.update(status='unknown', hold='선반 기록 대조 필요')
        return row
    row['source_slot'],row['destination_slot'] = slots[2:4]
    if 'pick' in completed:
        row['changes'].append(dict(slot=slots[2],before=1,after=0))
    if 'place' in completed:
        row['changes'].append(dict(slot=slots[3],before=0,after=1))
    if (order.get('last_observation') or {}).get('phase') == 'reservation_wait' and state == 'active':
        row['hold'] = '공유 구간 예약 대기'
    return row


def history(demo, verified):
    store = demo.journal
    if type(store) is not TeamShelfPersistentOrders:
        raise ValueError('requires a persistent simulated team shelf')
    with store._read() as db:
        orders = db.execute('SELECT request_id,product_id,state,result_json,error,fingerprint '
                            'FROM orders ORDER BY sequence DESC LIMIT 50').fetchall()
        events = {row[0]: [] for row in orders}
        for rid in events:
            for state,detail,at in db.execute('SELECT state,detail_json,at FROM order_events '
                    'WHERE request_id=? ORDER BY sequence DESC LIMIT 80',(rid,)):
                last = (json.loads(detail) if detail else {}).get('last_observation') or {}
                events[rid].append(dict(state=state,at=at,phase=last.get('phase'),node=last.get('current_node')))
    rows = []
    with store.slots._write() as db:
        for rid,product,state,raw,error,source in orders:
            result = json.loads(raw) if raw else {}
            order = dict(request_id=rid,product_id=product,status=state,assigned_robot=result.get('assigned_robot'),
                         last_observation=result.get('last_observation'),error=error,
                         approved=(source or '').startswith('synthetic-replenishment:'),events=events[rid][::-1])
            slots = db.execute('SELECT request_id,product_type,source_slot_id,destination_slot_id,state '
                               'FROM orders WHERE request_id=?',(rid,)).fetchone()
            actions = db.execute("SELECT phase,state,action_id FROM actions WHERE request_id=? "
                                 "AND phase IN ('pick','place') ORDER BY rowid",(rid,)).fetchall()
            rows.append(summarize(order,slots,actions,verified))
    return dict(verified=verified,orders=rows)
