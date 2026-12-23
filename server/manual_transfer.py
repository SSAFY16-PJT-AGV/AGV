"""One attended console for the two physical fleet IDs, with single-use plans."""
import re
import secrets
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from server.allocation_store import AllocationConflict
from server.field_map_planner import plan_field_route
from server.live_inventory import ACTIVE, PRODUCT_SHELVES, SHIPPING_SLOTS, PlanConflict
from server.live_mqtt import LivePublishError
from server.observation_access import require_local_observation_access
from server.route_occurrence import plan_patch_segment, plan_occurrence_segment

router = APIRouter(prefix='/control/transfer')
HOST = '127.0.0.1:8790'
VEHICLES = {'physical-1': 'AGV_01', 'physical-2': 'AGV_02'}
TTL = 60


def unavailable(runtime, robot, *, arm=True):
    if not runtime.manual_transfer:
        return '선반 조회 중 · AGV.cmd에서 통합 관제를 열어 주세요.'
    if robot not in runtime.robots or robot not in VEHICLES:
        return '이번 관제에 등록되지 않은 차량입니다.'
    if (not runtime.dispatch_enabled or runtime.stopped.is_set() or not runtime.mqtt.ready
            or runtime.operation_logs.source != 'live'):
        return '실물 관제 MQTT 연결과 작업 허가를 확인하세요.'
    if runtime.routes.active() or any(j['state'] in ACTIVE for j in runtime.inventory.snapshot()['jobs']):
        return '진행 중이거나 현장 확인이 필요한 작업이 있습니다.'
    state = runtime._current(robot)
    if not state:
        return '선택한 차량의 새 위치 보고를 기다립니다.'
    if state.get('hold_ready') is not True:
        return '차량 수신기의 정지 요청 구독을 확인하세요.'
    if not runtime._register_robots():
        return '등록 차량의 정차 위치, 진입 방향, 적재 상태와 연결을 확인하세요.'
    if arm and (state.get('task_capabilities') or {}).get('pick_place') is not True:
        return '이동만 가능 · 집기·놓기 수신기와 기체별 보정 상태를 확인하세요.'
    return ''


def _reserve(runtime, robot, source, destination):
    reason = unavailable(runtime, robot)
    if reason:
        raise PlanConflict(reason)
    job = runtime.inventory.reserve_transfer(source, destination)
    key = job['job_id']
    command = runtime._prepare(job, 'pick', robot)
    if command is None:
        if runtime.inventory.get_job(key)['state'] == 'reserved':
            runtime.inventory.cancel_reserved(key)
        raise PlanConflict('집기 경로 또는 관측을 확인하세요.')
    runtime.manual_job = key
    return key, command


def submit(runtime, source, destination, robot='physical-2'):
    """Internal pipeline entry. Web requests also require a fresh matching preview."""
    with runtime.lock:
        key, command = _reserve(runtime, robot, source, destination)
    runtime._publication(command)
    runtime.wake.set()
    return runtime.inventory.get_job(key)


def slot_view(snapshot):
    slots=[]
    for row in snapshot['slots']:
        slot={k:row[k] for k in ('slot_id','shelf_id','state','product_type','fresh','claimed_by')}
        slot['allowed_destinations']=[]
        if not slot['fresh']:
            slot.update(state='unknown',product_type=None)
        slots.append(slot)
    for src in slots:
        product=src['product_type']
        if src['state']!='occupied' or src['claimed_by'] or product not in PRODUCT_SHELVES:
            continue
        for dst in slots:
            if dst['state']!='empty' or dst['claimed_by']:
                continue
            if ((src['shelf_id']=='N01' and dst['shelf_id']==PRODUCT_SHELVES[product])
                    or (src['shelf_id']==PRODUCT_SHELVES[product] and dst['slot_id']==SHIPPING_SLOTS[product])):
                src['allowed_destinations'].append(dst['slot_id'])
    return slots


def _runtime(request):
    require_local_observation_access(request)
    runtime=getattr(request.app.state,'live_runtime',None)
    if runtime is None or runtime.operation_logs.source!='live':
        raise HTTPException(404)
    return runtime


def _access(request, *, viewer=True):
    web=request.app.state
    secret=getattr(web,'transfer_secret',None)
    keys=request.headers.getlist('x-field-session')
    return bool(secret and request.client.host=='127.0.0.1' and request.url.scheme=='http'
                and request.headers.getlist('host')==[HOST] and len(keys)==1 and keys[0].isascii()
                and secrets.compare_digest(secret,keys[0]) and not getattr(web,'field_station',None)
                and (not viewer or getattr(web,'twin_peers',None)))


def _entry(runtime, row):
    if not row:
        return None
    node = row['node']
    if node.startswith('D'):
        return node + ' · 선반 정차'
    for edge in runtime.map['edges']:
        if edge['id'] == row['incoming'].split('~')[0]:
            previous = edge['from'] if edge['to'] == node else edge['to']
            return previous + ' → ' + node
    return node


def _response(request, runtime):
    with runtime.lock:
        access = _access(request)
        unified = runtime.manual_transfer
        snapshot = runtime.inventory.snapshot()
        slots = slot_view(snapshot)
        pairs = any(s['allowed_destinations'] for s in slots)
        jobs = [dict(id=j['job_id'], source=j['source_slot_id'], destination=j['destination_slot_id'],
                     robot=j.get('robot_id'), product=j['product_type'], status=j['state'], reason=j.get('reason') or '')
                for j in reversed(snapshot['jobs'][-20:])]
        fleet = []
        active = {leg['robot']: leg for leg in runtime.routes.active()}
        for robot, name in VEHICLES.items():
            configured = robot in runtime.robots
            state = runtime._current(robot) or {}
            leg = active.get(robot)
            proof = runtime.routes.idle().get(robot)
            reason = unavailable(runtime, robot, arm=False)
            can_move = not reason and access
            if not reason:
                reason = unavailable(runtime, robot)
                if not access:
                    reason = '현재 관제 탭과 Unreal 연결을 확인하세요.'
                elif not reason and not pairs:
                    reason = '이동 가능 · 운반하려면 최근 확인된 상품과 빈칸이 필요합니다.'
            running = None
            if leg:
                running = dict(order_id=leg['order_id'], phase=leg['phase'], state=leg['state'],
                               nodes=leg['order']['nodes'],
                               can_hold=bool(_access(request, viewer=False) and unified and runtime.mqtt.ready
                                             and leg['order_id'] not in runtime.hold_attempts
                                             and runtime.mqtt.generation == leg['generation']))
                if leg['state'] == 'blocked':
                    reason = '정지·결과 미확인 · 현장에서 확인하세요. 자동 재출발하지 않습니다.'
            fleet.append(dict(robot=robot, name=name, configured=configured, node=state.get('last_node'),
                              entry=_entry(runtime, proof), status=state.get('status'), carrying=state.get('carrying'),
                              move=can_move, transfer=can_move and not reason, reason=reason, active=running))
        ready = any(r['transfer'] for r in fleet)
        reason = '' if ready else next((r['reason'] for r in fleet if r['configured']), '선반 조회 전용')
        logs = runtime.operation_logs.recent(20) if unified else []
        viewer = getattr(request.app.state, 'session_viewer', None)
        reopen = bool(unified and not access and _access(request, viewer=False)
                      and viewer and viewer.stopped())
        return JSONResponse(dict(unified=unified, fleet=fleet, slots=slots, jobs=jobs, logs=logs,
                                 enabled=ready, reason=reason, reopen_viewer=reopen), headers={'Cache-Control': 'no-store'})


class Instruction(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    robot: Literal['physical-1','physical-2']
    command: str


class Transfer(Instruction):
    ticket: str
    confirmed: bool


class Hold(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    robot: Literal['physical-1','physical-2']
    order_id: str


def _authorized(request, *, viewer=True):
    runtime = _runtime(request)
    if (not runtime.manual_transfer or not _access(request, viewer=viewer)
            or request.headers.getlist('origin') != ['http://' + HOST]
            or request.headers.getlist('content-type') != ['application/json']):
        raise HTTPException(403, '현재 통합 관제 탭과 연결 상태를 확인하세요.')
    return runtime


def _plan(runtime, body):
    robot = body.robot
    text = ' '.join(body.command.upper().split())
    move = re.fullmatch(r'(?:이동 )?(N0[1-8])', text)
    transfer = re.fullmatch(r'운반 (0?[1-9]|1[0-9]|2[0-4]) (0?[1-9]|1[0-9]|2[0-4])', text)
    if not move and not transfer:
        raise HTTPException(400, '이동 N03 또는 운반 07 21 형식으로 입력하세요.')
    reason = unavailable(runtime, robot, arm=bool(transfer))
    if reason:
        raise HTTPException(409, reason)
    parked = runtime.routes.idle()
    start = parked[robot]
    incoming = start['incoming']
    blocked = runtime.routes.blocked_resources(robot)
    pair, product = None, None
    if move:
        goals = [move[1]]
    else:
        source, destination = map(int, transfer.groups())
        slots = {s['slot_id']: s for s in slot_view(runtime.inventory.snapshot())}
        if destination not in slots[source]['allowed_destinations']:
            raise HTTPException(409, '상품과 해당 상품의 빈 목적지 칸을 다시 확인하세요.')
        product = slots[source]['product_type']
        pair = (source, destination)
        goals = ['D' + slots[n]['shelf_id'][1:] for n in pair]
    routes = []
    for goal in goals:
        try:
            route = plan_field_route(runtime.map, map_ref=runtime.map_ref, incoming_edge=incoming,
                                     goal=goal, blocked_resources=blocked)
            if len(set(route.nodes)) != len(route.nodes) or len(route.nodes) < 2:
                raise ValueError('no simple route')
            if move:
                plan_patch_segment(runtime.map, route.nodes)
            elif plan_occurrence_segment(runtime.map, route.nodes, 0).released_until != goal:
                raise ValueError('partial route')
        except ValueError:
            raise HTTPException(409, '출발지와 목적지, 다른 기체의 위치를 확인하세요. 해당 경로로 출발할 수 없습니다.')
        routes.append(route)
        incoming = route.edge_ids[-1]
    return dict(robot=robot, generation=runtime.mqtt.generation, parked=parked, routes=routes,
                pair=pair, product=product, entry=_entry(runtime, start))


@router.get('/state')
def state(request: Request):
    return _response(request, _runtime(request))


@router.post('/viewer')
def viewer(request: Request):
    _authorized(request, viewer=False)
    web = request.app.state
    owner = getattr(web, 'session_viewer', None)
    if owner is None or getattr(web, 'twin_peers', None):
        raise HTTPException(409, 'Unreal 연결 상태를 확인하세요.')
    try:
        if not owner.reopen():
            raise HTTPException(409, '현재 Unreal 창의 재접속을 기다려 주세요.')
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(503, 'Unreal 실행에 실패했습니다. 설치 경로와 빌드를 확인하세요.') from None
    return JSONResponse({'started': True}, headers={'Cache-Control': 'no-store'})


@router.post('/preview')
def preview(request: Request, body: Instruction):
    runtime = _authorized(request)
    with runtime.lock:
        runtime.manual_preview = None
        plan = _plan(runtime, body)
        key = secrets.token_urlsafe(24)
        runtime.manual_preview = (key, runtime.monotonic() + TTL, plan)
        return JSONResponse(dict(ticket=key, paths=[list(r.nodes) for r in plan['routes']], expires_in=TTL,
                                 product=plan['product'], entry=plan['entry']), headers={'Cache-Control': 'no-store'})


@router.post('/command')
def command(request: Request, body: Transfer):
    runtime = _authorized(request)
    if not body.confirmed:
        raise HTTPException(403, '실물 차량과 경로 확인이 필요합니다.')
    with runtime.lock:
        saved = runtime.manual_preview
        if not saved or not body.ticket.isascii() or not secrets.compare_digest(saved[0], body.ticket):
            raise HTTPException(409, '현재 주문의 경로를 다시 확인하세요.')
        runtime.manual_preview = None
        if runtime.monotonic() >= saved[1] or saved[2] != _plan(runtime, body):
            raise HTTPException(409, '차량 또는 경로가 변경됐거나 시간이 지났습니다. 다시 확인하세요.')
        plan = saved[2]
        robot = plan['robot']
        try:
            if plan['pair']:
                _, release = _reserve(runtime, robot, *plan['pair'])
            else:
                key = 'move-' + uuid.uuid4().hex
                generation = plan['generation']
                order = runtime.routes.prepare(key, 'move', robot, plan['parked'][robot]['session'],
                    generation, plan['routes'][0], {'type': 'none'}, key, runtime.clock())
                runtime.routes.attempt(key)
                release = (robot, order, generation)
        except (PlanConflict, AllocationConflict, ValueError):
            raise HTTPException(409, '경로 또는 상품 예약이 불가능합니다. 관제 상태를 확인하세요.')
    accepted = runtime._publication(release, authorized=lambda:
        _access(request) and runtime.monotonic() < saved[1]
        and runtime.routes.idle() == plan['parked'])
    runtime.wake.set()
    if not accepted:
        raise HTTPException(503, '실물 전송 결과 미확인 · 재전송하지 말고 차량을 확인하세요.')
    return _response(request, runtime)


@router.post('/hold')
def hold(request: Request, body: Hold):
    # A lost Unreal viewer must never disable an operator's stop request.
    runtime = _authorized(request, viewer=False)
    with runtime.lock:
        leg = runtime.routes.leg(body.order_id)
        if (not leg or leg['robot'] != body.robot or leg['state'] == 'finished'
                or leg['generation'] != runtime.mqtt.generation or body.order_id in runtime.hold_attempts):
            raise HTTPException(409, '현재 작업을 확인하세요. 이상 시 전원을 차단하세요.')
        runtime.manual_preview = None
        runtime.hold_attempts.add(body.order_id)
        runtime._block(leg, 'operator requested stop; physical confirmation required')
        msg = dict(robot_session=leg['session'], map_id=runtime.map_ref, order_id=body.order_id, seq=1)
    try:
        runtime.mqtt.publish_hold(body.robot, msg, expected_generation=leg['generation'],
            can_publish=lambda: runtime.routes.leg(body.order_id)['state'] == 'blocked',
            publish_guard=lambda: runtime.lock)
    except (LivePublishError, ValueError, OSError, RuntimeError):
        raise HTTPException(503, '정지 요청 전달 미확인 · 즉시 현장에서 전원을 차단하세요.')
    return _response(request, runtime)
