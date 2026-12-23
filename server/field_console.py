"""Opt-in local controls for individually supervised physical-2 releases."""
import json
import math
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from agv.nav.navmap import FWD
from field02 import operator_console as operator
from field02.active_station import active_folder
from server import charge_trip
from server.field_station import D08_ROUTE, FieldStation
from server.observation_access import require_local_observation_access


router = APIRouter(prefix='/control/drive')
HOST = '127.0.0.1:8790'
ORIGIN = 'http://' + HOST
NO_STORE = {'Cache-Control': 'no-store'}
BRIDGE = ('connecting', 'view_blocked', 'standby', 'verifying', 'ready', 'running', 'stopped', 'error',
          'gripping', 'grip_done', 'grip_failed')
GRIP_COMMAND = 'empty_grip_02'
GRIP_KEYS = {'confirmed', 'command', 'consent', 'nonce'}
SESSION = re.compile('[a-f0-9]{16}')
PATCHES = tuple(f'N{i:02d}' for i in range(1, 9))


def _pose(mission, node, entry):
    if node == 'D08':
        # The order names the map entry, but Inward.report faces back toward N08.
        x, y, th = mission.geom.along(entry + '~r', 0)
        return dict(x=round(x, 1), y=round(y, 1), th=round(th, 1), src='start')
    x, y = mission.geom.nodes[node]
    return dict(x=round(x, 1), y=round(y, 1),
                th=round(mission.geom.heading_at_end(entry), 1), src='node')


def _origins(mission):
    """Offer mainline headings and the single verified inward D08 departure."""
    graph = mission.map
    result = []
    for node in PATCHES:
        if node not in graph.nodes or graph.kind(node) != 'patch':
            continue
        for entry in graph.edges_into(node):
            previous = graph.edges[entry]['from']
            if graph.kind(previous) not in ('patch', 'merge', 'split'):
                continue
            try:
                pose = _pose(mission, node, entry)
                if charge_trip.start_edge(graph, mission.geom, node, pose) == entry:
                    result.append(dict(node=node, entry=entry, from_node=previous))
            except (KeyError, ValueError, TypeError):
                continue
    if graph.spur_parent('D08') == 'N08':
        try:
            entry = graph.entry_at('D08')['id']
            graph.spur_exit('D08', D08_ROUTE, 'N03')
            pose = _pose(mission, 'D08', entry)
            if charge_trip.start_edge(graph, mission.geom, 'D08', pose) == entry:
                result.append(dict(node='D08', entry=entry, from_node='N08'))
        except (KeyError, ValueError, TypeError):
            pass
    return result


def _route(mission, origin, entry, destination):
    """One confirmed start, one empty release, no shelf stops or extensions."""
    try:
        orders = charge_trip.plan_trip(mission.session, origin, entry, [destination])
        nodes = orders[1]['nodes']
        expected = dict(order_id=mission.session + '-transit', seq=1, map_id=operator.MAP,
                        nodes=nodes, released_until=destination, action_at_end={'type': 'none'})
        graph = mission.map
        mainline = nodes
        if origin == 'D08':
            if tuple(nodes) != D08_ROUTE or graph.entry_at(origin)['id'] != entry:
                raise ValueError('unexpected D08 path')
            graph.spur_exit(origin, nodes, destination)
            mainline = nodes[1:]
        if (orders != {1: expected} or len(nodes) < 2 or len(set(nodes)) != len(nodes)
                or nodes[0] != origin or nodes[-1] != destination
                or any(graph.kind(n) not in ('patch', 'split', 'merge') for n in mainline)
                or any(not any(graph.edges[e]['from'] == left for e in graph.edges_into(right))
                       for left, right in zip(mainline, mainline[1:]))):
            raise ValueError('unsupported release')
        return expected
    except (KeyError, IndexError, TypeError, ValueError, RuntimeError):
        _fail(409, '이 방향과 목적지에 대해 본선 단일 이동 경로를 확인할 수 없습니다.')


def _fail(status, message):
    raise HTTPException(status_code=status, detail=message, headers=NO_STORE)


def _access(request):
    require_local_observation_access(request)
    headers = request.headers
    origins = headers.getlist('origin')
    if (request.client.host != '127.0.0.1' or request.url.scheme != 'http'
            or headers.getlist('host') != [HOST] or origins not in ([], [ORIGIN])
            or (request.method == 'POST' and
                (origins != [ORIGIN] or headers.getlist('content-type') != ['application/json']))):
        _fail(403, '로컬 관제 창에서만 사용할 수 있습니다.')
    web = getattr(request.app.state, 'field_console', None)
    svc = getattr(request.app.state, 'field_station', None)
    cfg = getattr(svc, 'config', None)
    if (not isinstance(web, FieldConsole) or not isinstance(svc, FieldStation)
            or not isinstance(cfg, dict) or cfg.get('slot') != '02'
            or cfg.get('robot_id') != 'physical-2' or cfg.get('editor_port') != 8790
            or 'stops' in cfg or svc.choose is not True or svc.m.slot != '02'
            or svc.m.robot_id != 'physical-2' or svc.base != 'agv/physical-2/'
            or not isinstance(cfg.get('session'), str) or not SESSION.fullmatch(cfg['session'])):
        _fail(404, '2호기 전용 관제가 비활성화되어 있습니다.')
    keys = headers.getlist('x-field-session')
    if len(keys) != 1 or not keys[0].isascii() or not secrets.compare_digest(web._secret, keys[0]):
        _fail(403, '현재 관제 창을 다시 확인하세요.')
    return web, svc


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('duplicate field')
    return data


def _mission(request, svc):
    # The tab secret lasts for the whole process. Never reuse an old order's
    # approval after a rotation. Legacy callers may enter the first mission only.
    values = request.headers.getlist('x-field-mission')
    if not values and svc.m.session == svc.config['session']:
        return
    if values != [svc.m.session]:
        _fail(409, '이미 끝난 명령입니다. 현재 정차 위치와 경로를 다시 확인하세요.')


async def _body(request, keys, alternative=None):
    raw = await request.body()
    try:
        data = json.loads(raw.decode('utf8'), object_pairs_hook=_unique) if len(raw) <= 512 else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or set(data) not in (keys, alternative) or data['confirmed'] is not True:
        _fail(400, '정확한 요청과 현장 확인이 필요합니다.')
    return data


class FieldConsole:
    """One instance per PC station. All mutable authorization state uses svc.lock."""

    def __init__(self, secret, bridge, viewer_ready=None):
        if not isinstance(secret, str) or not re.fullmatch('[0-9a-zA-Z_-]{32,128}', secret):
            raise ValueError('invalid web session')
        self._secret = secret
        self.bridge = bridge
        self.viewer_ready = viewer_ready
        self._pin = None
        self._prepared = None
        self._attempted = False
        self._blocked = None
        self._selection = None
        self._route = ()
        self._tab_seen = False
        self._grip_offer = None
        self._grip_used = False

    def _clean(self, obj):
        # Never serialize arbitrary bridge fields, exceptions, or bearer/key text.
        if isinstance(obj, str):
            text = obj.replace(self._secret, '[비공개]')
            return re.sub(r'[a-zA-Z0-9_+/=-]{32,}', '[비공개]', text)[:320]
        if isinstance(obj, dict):
            return {self._clean(k): self._clean(v) for k, v in obj.items()
                    if isinstance(k, str) and not re.search('key|token|password|secret|authorization', k, re.I)}
        if isinstance(obj, (tuple, list)):
            return [self._clean(item) for item in obj]
        if obj is None or type(obj) in (int, bool) or (type(obj) is float and math.isfinite(obj)):
            return obj
        return None

    def _bridge(self):
        try:
            obj = self.bridge.status()
            if obj['state'] in BRIDGE and isinstance(obj['message'], str):
                return dict(state=obj['state'], message=obj['message']), True
        except Exception:
            pass
        return dict(state='error', message='수신기 상태를 읽을 수 없습니다.'), False

    def _history(self):
        rows = []
        try:
            for item in self.bridge.history()[-100:]:
                ts = item.get('ts', item.get('at'))
                if all(isinstance(s, str) for s in (ts, item.get('kind'), item.get('message'))):
                    rows.append(dict(at=ts, ts=ts, kind=item['kind'], message=item['message'],
                                     session=item.get('session')))
        except Exception:
            pass
        return rows

    def _log(self, kind, message, *, required=False):
        try:
            self.bridge.log(kind, message)
        except Exception:
            if required:
                _fail(409, '감독 기록을 저장할 수 없어 요청하지 않았습니다.')

    def _active(self, svc, *, used=False):
        folder, session = svc.folder, svc.m.session
        first = svc.config['session']
        journal = folder if session == first else folder / session
        if self._pin is None:
            self._pin = (svc, folder, first)
        parent = folder.parent
        if (self._pin != (svc, folder, session) or not SESSION.fullmatch(session) or svc.order_folder != journal
                or parent.parent != operator.ROOT or not re.fullmatch('transit-[0-9a-f]{32}', parent.name)
                or getattr(self.bridge, 'session', session) != session
                or getattr(self.bridge, 'folder', folder) != folder
                or getattr(self.bridge, 'order_folder', journal) != journal
                or getattr(self.bridge, 'station', svc) is not svc
                or not svc.running or svc.shutdown_requested.is_set()):
            return False
        try:
            config, key = folder / 'session.json', folder / 'local.key'
            pointer = folder / 'west-session.json'
            if session == first:
                if pointer.exists() or pointer.is_symlink():
                    return False
            elif (journal.resolve(strict=True) != journal or pointer.resolve(strict=True) != pointer
                  or pointer.stat().st_size > 4096
                  or json.loads(pointer.read_bytes()) != dict(previous=first,session=session)):
                return False
            for name in ('submitted.json', operator.MARK):
                path = journal / name
                if path.is_symlink() or path.exists() != used or (used and not path.is_file()):
                    return False
            return (active_folder(parent) == folder and config.resolve(strict=True) == config
                    and config.stat().st_size <= 4096 and json.loads(config.read_bytes()) == svc.config
                    and key.resolve(strict=True) == key and key.is_file()
                    and not any((p/'STOP').exists() or (p/'STOP').is_symlink() for p in (folder,journal)))
        except operator.ERRORS:
            return False

    def _snapshot(self, svc):
        snap = svc.status_snapshot()
        bridge, available = self._bridge()
        try:
            viewer = self.viewer_ready is not None and self.viewer_ready() is True
        except Exception:
            viewer = False
        row = snap['robot']
        now = time.monotonic()
        elapsed = None if self._prepared is None else now - self._prepared
        valid = elapsed is not None and 0 <= elapsed < 60 and not self._blocked and not self._attempted
        fresh = (row['link'] == 'ONLINE' and svc.m.received is not None
                 and 0 <= now - svc.m.received < .5 and operator._fresh(snap))
        origins = _origins(svc.m)
        origin, entry, destination = self._selection or (None, None, None)
        confirmed = snap.get('last_confirmed')
        agrees = ((confirmed is None or confirmed == dict(node=origin, entry=entry))
                  and svc.m.origin in (None, (origin, entry))
                  and any((item['node'], item['entry']) == (origin, entry) for item in origins))
        plan = prepare = move = reconnect = False
        if self._grip_used:
            reason = ('빈 집게 시험 중입니다. 이상이 있으면 즉시 현장에서 전원을 차단하세요.'
                      if bridge['state'] == 'gripping' else
                      '집게의 정지와 전원 상태를 현장에서 확인하세요. 주행하려면 새 세션이 필요합니다.')
        elif self._blocked:
            reason = self._blocked
        elif snap['sent'] or self._attempted:
            reason = '이미 요청한 세션입니다. 재전송하지 않습니다.'
        elif not self._active(svc):
            reason = '현재 2호기 세션과 기록을 확인하세요.'
        elif snap['broker'] is not True or snap['editor'] is not True or not viewer:
            reason = '브로커, 관제 감시, Unreal 연결을 확인하세요.'
        elif bridge['state'] == 'view_blocked':
            reason = '카메라 자세 확인 전에는 위치 보고와 출발이 보류됩니다. 다시 로그인할 필요는 없습니다.'
        elif (snap['phase'] == 'WAIT' and not svc.m.online and row['link'] == 'OFFLINE'
              and snap['last'] is None and self._prepared is None and available):
            unused = not any(getattr(self.bridge, name, False) for name in
                             ('armed', 'approved', 'accepted', 'result'))
            plan = unused and bridge['state'] == 'standby'
            prepare = plan and self._selection is not None and agrees
            reconnect = unused and bridge['state'] == 'error' and callable(getattr(self.bridge, 'reconnect', None))
            reason = ('현장 확인 후 카메라 검증을 시작할 수 있습니다.' if prepare else
                      '현장에서 출발 위치와 진입 방향, 목적지를 확인하고 경로를 선택하세요.' if plan else
                      '수신기 연결을 다시 시도할 수 있습니다.' if reconnect else '수신기 연결 대기 중입니다.')
        elif self._prepared is not None and not valid:
            reason = '검증 요청 후 60초가 지났습니다. 새 세션이 필요합니다.'
        elif not valid or not self._selection or bridge['state'] != 'ready' or not fresh:
            reason = '수신기와 새 정차 보고를 기다리고 있습니다.'
        elif (not agrees or svc.m.origin != (origin, entry)
              or getattr(self.bridge, 'planned_route', None) != self._route
              or getattr(self.bridge, 'origin', origin) != origin
              or getattr(self.bridge, 'entry', entry) != entry
              or getattr(self.bridge, 'destination', destination) != destination
              or (origin == 'D08' and 'dir' not in (snap['last'] or {}))):
            reason = '선택한 경로와 기체의 실제 출발 위치 또는 진입 방향이 다릅니다.'
        else:
            # A mainline heading is unknown until the spur exit is acquired.
            direction = None if origin == 'D08' else ('fwd' if svc.m.map.dir(entry) == FWD else 'rev')
            match, reason = operator._confirmed_readiness(
                snap, svc.folder.parent.name[8:], origin, entry, direction, _pose(svc.m, origin, entry),
                '차체 앞끝을 D08 끝에 맞추고 N08을 바라보는지 확인하세요.' if origin == 'D08' else f'{origin} 중앙과 진입 방향을 확인하세요.',
                f'{origin} 정차 확인 · {destination}까지 빈 차 이동 가능')
            move = bool(match and match == (svc.folder, svc.order_folder, svc.m.session, svc.m.device)
                        and svc.m.online and svc.m.received >= self._prepared)
            if match and not move:
                reason = '정차 보고와 현재 세션이 일치하지 않습니다.'
        # Bind the permit to the same unused, supervised standby receiver as
        # the drive controls. A stale tab or replacement SSH trial loses it.
        grip = (plan and getattr(self.bridge, 'supports_grip', False) is True
                and callable(getattr(self.bridge, 'grip', None))
                and callable(getattr(self.bridge, 'stop_grip', None))
                and not svc.m.orders and svc.m.order is None and svc.m.device is None
                and not (svc.order_folder / 'armed.json').exists())
        trial = getattr(self.bridge, 'trial', None)
        if not grip:
            self._grip_offer = None
        elif (not self._grip_offer or trial != self._grip_offer[0]
              or not 0 <= now - self._grip_offer[1] < 90):
            self._grip_offer = (trial, now, secrets.token_urlsafe(18))
        robot = {k: row.get(k) for k in ('id', 'link', 'status', 'node', 'position', 'age', 'plan')}
        can_next = bool(self._attempted and not self._grip_used and snap['sent']
                        and snap['phase'] in ('PARKED','RECOVERY','FAILED','ABORT')
                        and not svc.m.online and row['link']=='OFFLINE'
                        and snap['broker'] is True and snap['editor'] is True and viewer
                        and available and bridge['state']=='stopped'
                        and self._active(svc,used=True)
                        and callable(getattr(self.bridge,'awaiting_next',None))
                        and self.bridge.awaiting_next(svc.m.session))
        next_reason = ('차체가 완전히 멈춘 위치를 확인하세요. 다음 명령은 별도로 승인합니다.'
                       if can_next else '제동 결과와 수신기 대기 신호를 확인 중입니다.' if snap['sent'] else '')
        if can_next:
            reason = next_reason
        return dict(ok=True, session=svc.m.session, phase=snap['phase'], bridge=bridge, robot=robot,
                    can_next=can_next, next_reason=next_reason,
                    allow_grip=grip, grip_nonce=self._grip_offer[2] if grip else None,
                    broker=snap['broker'], editor=snap['editor'], viewer_ready=viewer, fresh=fresh,
                    sent=snap['sent'], order=svc.m.order if snap['sent'] else None,
                    route_check=snap.get('route_check'), last_confirmed=confirmed,
                    origins=origins, origin=origin, entry=entry, destination=destination,
                    route=list(self._route), allow_plan=plan,
                    allow_prepare=prepare, allow_move=move, allow_reconnect=reconnect, reason=reason,
                    remaining_s=math.ceil(60 - elapsed) if valid else 0)

    def _response(self, svc):
        payload = self._snapshot(svc)
        payload['history'] = self._history()
        return JSONResponse(self._clean(payload), headers=NO_STORE)

    def plan(self, svc, origin, entry, destination):
        state = self._snapshot(svc)
        if not state['allow_plan']:
            _fail(409, state['reason'])
        if (destination not in PATCHES or origin == destination
                or not any((item['node'], item['entry']) == (origin, entry) for item in state['origins'])):
            _fail(400, '출발 위치와 차체 방향을 확인하고 N01~N08 중 출발지와 다른 목적지를 선택하세요.')
        if origin == 'D08' and destination != 'N03':
            _fail(400, 'D08에서 출발할 때는 N08을 바라보고 목적지를 N03으로 선택하세요.')
        if (state['last_confirmed'] not in (None, dict(node=origin, entry=entry))
                or svc.m.origin not in (None, (origin, entry))):
            _fail(409, '최근 확인한 정차 위치와 진입 방향이 다릅니다.')
        order = _route(svc.m, origin, entry, destination)
        self._log('plan', f'{origin} ({entry}) · ' + ' → '.join(order['nodes']), required=True)
        self._selection = (origin, entry, destination)
        self._route = tuple(order['nodes'])
        self._grip_offer = None
        return self._response(svc)

    def prepare(self, svc):
        state = self._snapshot(svc)
        if not state['allow_prepare']:
            _fail(409, state['reason'])
        origin, entry, destination = self._selection
        self._log('prepare', f'{origin} ({entry}) 카메라 검증 요청', required=True)
        if not self._snapshot(svc)['allow_prepare']:
            _fail(409, '현장 확인 조건이 변경되었습니다.')
        self._prepared = time.monotonic()
        try:
            self.bridge.planned_route = self._route
            self.bridge.prepare(origin, entry, destination)
        except Exception:
            self._blocked = '카메라 검증이 중단되었습니다. 새 세션이 필요합니다.'
            self._log('error', '카메라 검증 요청 실패')
            _fail(409, '카메라 검증을 시작할 수 없습니다.')
        self._log('prepare', '카메라 검증 요청 접수')
        return self._response(svc)

    def reconnect(self, svc):
        state = self._snapshot(svc)
        if not state['allow_reconnect']:
            _fail(409, state['reason'])
        self._log('reconnect', '수신기 재연결 요청', required=True)
        self._selection, self._route = None, ()
        try:
            self.bridge.reconnect()
        except Exception:
            self._log('error', '수신기 재연결 요청 실패')
            _fail(409, '수신기를 다시 연결할 수 없습니다.')
        self._log('reconnect', '수신기 재연결 요청 접수')
        return self._response(svc)

    def next_order(self, svc, previous):
        if previous != svc.m.session or not self._snapshot(svc)['can_next']:
            _fail(409, '이전 명령의 제동 결과와 수신기 대기 상태를 확인하세요.')
        self._log('confirmed_stop', '현장 정지 확인 · 이전 명령 종료', required=True)
        try:
            new = svc.next_mission(previous, confirmed=True,
                                   stop_commanded=self.bridge.awaiting_next(previous))
            self.bridge.next_mission(previous, new)
        except Exception:
            self._blocked = '다음 명령 준비 실패 · 이전 명령은 재전송하지 않습니다.'
            self._log('error', self._blocked)
            _fail(409, self._blocked)
        self._pin = (svc, svc.folder, new)
        self._prepared = self._selection = self._blocked = self._grip_offer = None
        self._route = ()
        self._attempted = False
        return self._response(svc)

    def move(self, svc, command):
        if not self._selection or command != '이동 ' + self._selection[2]:
            _fail(409, '현장에서 확인한 경로와 같은 목적지만 요청할 수 있습니다.')
        origin, entry, destination = self._selection
        state = self._snapshot(svc)
        if not state['allow_move']:
            _fail(409, state['reason'])
        self._log('move', f'{origin} → {destination} 빈 차 이동 요청', required=True)
        expected = _route(svc.m, origin, entry, destination)
        if tuple(expected['nodes']) != self._route:
            _fail(409, '확인한 경로가 변경되어 이동을 중단합니다.')
        # Recheck after the audit write. Share the exclusive reservation
        # with the local terminal, including on an uncertain publish.
        state = self._snapshot(svc)
        if not state['allow_move']:
            self._log('error', '출발 조건 변경으로 이동 취소')
            _fail(409, state['reason'])
        self._attempted = True
        try:
            with (svc.order_folder / operator.MARK).open('xb') as f:
                f.write(f'{origin} {entry} -> {destination} (web)\n'.encode('ascii'))
            if not 0 <= time.monotonic() - self._prepared < 60:
                raise ValueError('expired permit')
            order = svc.submit(command)
            if order != expected:
                svc.operator_stop()
                raise ValueError('unexpected release')
        except Exception:
            self._log('error', '이동 접수 확인 실패 · 재전송 금지')
            _fail(409, '접수를 확인할 수 없습니다. 재전송하지 말고 현장에서 차량을 확인하세요.')
        self._log('move', f'관제에서 {destination} 주문 접수')
        return self._response(svc)

    def grip(self, svc, nonce, consent):
        from field02.grip02 import GRIP_CONFIRMATIONS
        if (not isinstance(consent, dict) or set(consent) != {'robot', *GRIP_CONFIRMATIONS}
                or consent['robot'] != 'physical-2'
                or any(consent[k] is not True for k in GRIP_CONFIRMATIONS)):
            _fail(400, '2호기 빈 집게 시험에 필요한 확인 항목을 모두 확인하세요.')

        def validate():
            state = self._snapshot(svc)
            if (not state['allow_grip'] or not isinstance(nonce, str) or not nonce.isascii()
                    or not secrets.compare_digest(nonce, state['grip_nonce'])):
                _fail(409, '집게 시험 승인 조건이 바뀌었습니다. 현재 연결과 현장 상태를 확인하세요.')

        validate()
        self._log('grip', '현장 승인 · 2호기 빈 집게 4축 651 → 621 → 651 · 토크 유지', required=True)
        validate()
        # Reserve before handing off to the receiver. An uncertain write
        # consumes the same one-shot permit as a successful dispatch.
        self._grip_used = self._attempted = True
        self._grip_offer = None
        try:
            with (svc.order_folder / operator.MARK).open('xb') as f:
                f.write(b'physical-2 empty gripper test (web)\n')
            self.bridge.grip(consent)
        except Exception:
            self._log('error', '집게 시험 접수 미확인 · 재전송 금지')
            _fail(409, '집게 시험의 접수를 확인할 수 없습니다. 현장에서 정지와 전원을 확인하세요.')
        return self._response(svc)

    def stop(self, svc):
        # Never require a working bridge, a valid prepare or a viewer for a stop.
        self._blocked = '정지 요청 후에는 새 세션이 필요합니다.'
        self._log('stop', '2호기 정지 요청')
        try:
            if self._grip_used:
                if self.bridge.state == 'gripping':
                    self.bridge.stop_grip()
            else:
                svc.operator_stop()
        except Exception:
            self._log('error', '정지 요청 확인 실패')
            _fail(503, '정지 요청을 확인할 수 없습니다. 현장에서 즉시 확인하세요.')
        self._log('stop', '정지 요청 처리 · 현장 정차 확인 필요')
        return self._response(svc)


@router.get('/state')
def state(request: Request):
    web, svc = _access(request)
    with svc.lock:
        if not web._tab_seen:
            web._log('web', '현재 세션의 주행 관제 탭 인증 확인')
            web._tab_seen = True
        return web._response(svc)


@router.post('/plan')
async def plan(request: Request):
    web, svc = _access(request)
    body = await _body(request, {'origin', 'entry', 'destination', 'confirmed'})
    with svc.lock:
        _mission(request,svc)
        return web.plan(svc, body['origin'], body['entry'], body['destination'])


@router.post('/prepare')
async def prepare(request: Request):
    web, svc = _access(request)
    await _body(request, {'confirmed'})
    with svc.lock:
        _mission(request,svc)
        return web.prepare(svc)


@router.post('/command')
async def command(request: Request):
    web, svc = _access(request)
    body = await _body(request, {'command', 'confirmed'}, GRIP_KEYS)
    with svc.lock:
        if body['command'] != '정지' or 'consent' in body:
            _mission(request,svc)
        if 'consent' in body:
            if body['command'] != GRIP_COMMAND:
                _fail(400, '빈 집게 시험 요청 형식을 확인하세요.')
            return web.grip(svc, body['nonce'], body['consent'])
        if body['command'] == '정지':
            return web.stop(svc)
        text = body['command']
        if isinstance(text, str) and re.fullmatch('이동 N0[1-8]', text):
            return web.move(svc, text)
        _fail(400, '이동 N01~N08 또는 정지만 가능합니다.')


@router.post('/reconnect')
async def reconnect(request: Request):
    web, svc = _access(request)
    await _body(request, {'confirmed'})
    with svc.lock:
        _mission(request,svc)
        return web.reconnect(svc)


@router.post('/next')
async def next_order(request: Request):
    web, svc = _access(request)
    body = await _body(request, {'session','confirmed'})
    with svc.lock:
        _mission(request,svc)
        return web.next_order(svc, body['session'])
