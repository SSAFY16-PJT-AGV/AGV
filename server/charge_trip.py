"""Plan an empty trip from the idle receiver's confirmed node and heading."""
import json
import math
import re
from pathlib import Path
import subprocess
import threading
import time

import paho.mqtt.client as mqtt

from agv.link import MapGeometry
from agv.link.orders import OrderBook, release_index
from agv.nav import NavMap
from agv.nav.navmap import FWD
from server.empty_trip import MAP, RAW, Mission, Service
from server.field_map_planner import plan_field_route
from server.field_robot_contract import validate_field_robot_order
from server.patch_route_orders import load_patch_routes, mapped_leg
from server.route_evidence import RouteEvidence, recovery_path

END = ('FAILED', 'STOP', 'DONE')
ROUTE_HOLD = ('LOCATING', 'REPLAN')
MILK_STOPS = ('N01', 'N02')
PREPARATION_TIMEOUT = 65.  # 60 s for the round trip plus final report delivery.


class OutdatedReport(ValueError):
    """A transport duplicate must not refresh the position or stop the broker."""


class InvalidProjection(ValueError):
    """Discard a corrupt display sample without changing the motion authority."""


def _estimated(msg):
    source = (msg.get('pose') or {}).get('src')
    return source == 'interp' or (source == 'spur' and msg.get('progress') is not None)


def start_edge(navmap, geom, node, pose):
    """Resolve the reported heading using the same shape and rounding as LinkController."""
    if node not in geom.nodes or not pose:
        raise ValueError('missing start pose')
    if any(type(pose.get(k)) not in (float, int) or not math.isfinite(pose[k])
           for k in ('x', 'y', 'th')):
        raise ValueError('invalid start pose')
    if not -180 <= pose['th'] <= 180:
        raise ValueError('invalid start heading')
    if (pose['x'], pose['y']) != tuple(round(v, 1) for v in geom.nodes[node]):
        raise ValueError('start node and coordinates disagree')
    if navmap.kind(node) == 'spur_end':
        entry = navmap.entry_at(node)['id']
        candidates = [(entry, geom.heading_at_start(entry + '~r'))]
    else:
        if pose.get('src') != 'node':
            raise ValueError('mainline start requires a confirmed node pose and heading')
        candidates = [(e, geom.heading_at_end(e)) for e in navmap.edges_into(node)]
    matches = [e for e, th in candidates if th is not None and
               (round(th, 1) - pose['th']) % 360 == 0]
    if len(matches) != 1:
        raise ValueError('unknown or ambiguous start direction')
    return matches[0]


def plan_trip(session, current, entry, stops):
    """Carry the final directed edge of each leg into the next planner call."""
    patch_routes = load_patch_routes(RAW)
    graph = NavMap(RAW)
    nodes, legs = [current], []
    for target in stops:
        if target == nodes[-1]:
            continue
        leg = plan_field_route(RAW, map_ref=MAP, incoming_edge=entry, goal=target)
        if not leg.edge_ids or leg.nodes[0] != nodes[-1] or target in leg.nodes[1:-1]:
            raise ValueError('ambiguous stop or mismatched start')
        path = mapped_leg(leg, graph, patch_routes)
        nodes.extend(path[1:])
        legs.append(path)
        entry = leg.edge_ids[-1]
    if not legs:
        raise ValueError('already at destination')

    # Keep the team's normal extension protocol on simple paths. A trip
    # revisiting a node uses completed, individually identifiable orders
    # at actual stops. Never infer a second visit from the first receipt.
    separate = len(set(nodes)) != len(nodes)
    orders = {}
    book = OrderBook(MAP)
    for leg in legs:
        turns = [i for i in range(1, len(leg)-1) if leg[i-1] == leg[i+1]]
        begin = 0
        for end in turns + [len(leg)-1]:
            index = len(orders) + 1
            path = leg[begin:end+1] if separate else nodes
            if len(set(path)) != len(path):
                raise ValueError('ambiguous loop without a confirmed stop')
            oid = session + '-transit' + ('-%d' % index if separate else '')
            order = dict(order_id=oid, seq=1 if separate else index, map_id=MAP,
                         nodes=path, released_until=leg[end], action_at_end={'type': 'none'})
            if index == 1 and graph.spur_parent(current):
                graph.spur_exit(current, path, order['released_until'])
            validate_field_robot_order(order)
            book.commit(book.check(order))
            if separate:
                book.mark_finished()  # offline protocol validation only
            orders[index] = order
            begin = end
    return orders


class ChargeMission(Mission):
    def __init__(self, session, stops=None):
        super().__init__(session, defer_route=True)
        if not re.fullmatch('[a-f0-9]{16}', session):
            raise ValueError('bad session')
        self.map, self.geom = NavMap(RAW), MapGeometry(RAW)
        self.targets = MILK_STOPS if stops is None else stops
        if (not isinstance(self.targets, (list, tuple)) or not 1 <= len(self.targets) <= 2
                or any(not isinstance(n, str) or n not in self.map.nodes for n in self.targets)
                or len(set(self.targets)) != len(self.targets)
                or any(self.map.kind(n) == 'spur_end' for n in self.targets[:-1])):
            raise ValueError('expected a destination and optional mainline stop')
        if stops is not None:
            self.command = '이동'
        self.origin = None
        self.last_confirmed = None
        self.orders = {}
        self.releases = {}
        # Last confirmed waypoint. Projected coordinates belong to the
        # editor only, even when _walk has crossed several map edges.
        self.route_index = 0
        self.release_index = 0
        self.online = False
        self.device = None
        self.release = 0
        self.stops = {}
        self.waiting = None
        self._clock_offset = None
        self._online_since = None
        self.evidence = None
        self.remaining = list(self.targets)
        self.replan = None
        self.held_at = None
        self.obs_id = None

    @property
    def route_check(self):
        return self.evidence.check if self.evidence else None

    def prepare(self, targets):
        """Plan from the idle heading. No order is sent here."""
        if self.sent or self.origin is None or not 1 <= len(targets) <= 2:
            raise ValueError('unavailable origin or invalid destinations')
        orders = plan_trip(self.session, *self.origin, targets)
        self.targets = list(targets)
        self.remaining = list(targets)
        self.orders = orders
        self.releases = {i: o['released_until'] for i, o in orders.items()}
        self.order = orders[1]

    def _begin_evidence(self, start):
        last = max(self.obs_id or 0, self.evidence.last_id if self.evidence else 0)
        incoming = self.evidence.location if self.evidence else self.origin
        path = self.order['nodes'][start:self.release_index+1]
        self.evidence = RouteEvidence(self.map, path)
        if incoming and incoming[0] == path[0] and not self.map.spur_parent(path[0]):
            self.evidence.entry = incoming[1]
        self.evidence.last_id = last

    def advance_release(self, index):
        """Record a validated extension after both stop proofs. Keep the unserved targets."""
        if self.remaining and self.remaining[0] == self.releases[self.release]:
            self.remaining.pop(0)
        self.order = self.orders[index]
        self.route_index = 0 if self.order['seq'] == 1 else self.release_index
        self.release_index = release_index(self.order['nodes'], self.releases[index], self.route_index + 1)
        self._begin_evidence(self.route_index)
        self.release, self.phase, self.waiting = index, 'TO_' + self.releases[index], None

    def hold(self, reason):
        """Revoke further releases. HOLDING means a stop is still unconfirmed."""
        self.phase, self.reason = 'HOLDING', reason
        self.replan = self.held_at = self.waiting = None
        self.stops.clear()

    def _camera_hold(self, msg):
        """Either MQTT topic may arrive first. Pair the state with its observation."""
        if self.phase == 'HOLDING':
            return True
        if self.obs_id is None or self.obs_id != self.evidence.last_id:
            return False
        if self.evidence.wrong_way:
            self.hold('off_route')
        elif self.evidence.conflict and 'patch' in (self.evidence.check or {}):
            # A patch unreachable from the last confirmed entry is different
            # from an overlapping split with no confirmed exit yet.
            self.hold('unresolved_patch')
        elif (not _estimated(msg) and msg.get('next_node') is not None
              and msg.get('braking_at') == msg.get('last_node') == self.releases[self.release]
              and self.evidence.waypoint != msg['last_node']):
            # A state may precede its camera observation on the other topic.
            # The paired observation must actually identify this stop.
            self.hold('route_conflict')
        else:
            return False
        return True

    def _active_report(self, msg, stage):
        return (self.sent and stage == self.release and msg.get('released_until') == self.releases[stage]
                and not msg.get('rejected') and msg.get('carrying') is None and msg.get('task') is None)

    def _route_hold(self, msg, stage):
        """Intercept a credible deviation before normal route/arrival validation."""
        error, status = msg.get('error'), msg.get('status')
        if not self._active_report(msg, stage):
            if error == 'nav_off_route' or self.phase in ROUTE_HOLD + ('HOLDING',):
                raise ValueError('route hold identity mismatch')
            return False
        if 'obs_id' in msg:
            number = msg['obs_id']
            if type(number) is not int or number < (self.obs_id or 0):
                raise ValueError('invalid observation counter')
            self.obs_id = number
        if status == 'ERROR':
            self._locate(msg)
            return True
        if error is not None:
            self.hold(str(error)[:180])
            return True
        if status in ('WAITING', 'IDLE') and (self.phase in ROUTE_HOLD + ('HOLDING',)
                or ((self.obs_id is not None or self.evidence.last_id)
                    and (self.evidence.conflict or msg.get('last_node') != self.releases[stage]
                         or self._arrival_conflict(msg, stage)))):
            self._locate(msg)
            return True
        if self.phase in ROUTE_HOLD and status == 'MOVING':
            self.hold('unexpected motion after route hold')
            return True
        if self.phase in ROUTE_HOLD:
            raise ValueError('unexpected motion after route hold')
        return status == 'MOVING' and self._camera_hold(msg)

    def _locate(self, msg):
        """A stopped camera observation can give us a route, never a movement permit."""
        # The receiver acknowledges *every* scoped hold as nav_off_route.
        # Keep the actual trigger, including operator holds and uncertainty.
        reason = msg.get('error')
        if reason in (None, 'nav_off_route') and self.reason and self.reason != 'route_unavailable':
            reason = self.reason
        if not reason:
            reason = 'receiver error' if msg['status'] == 'ERROR' else 'nav_off_route'
        self.phase, self.reason = 'LOCATING', str(reason)[:180]
        self.replan = self.held_at = self.waiting = None
        self.stops.clear()
        node, pose = msg.get('last_node'), msg.get('pose')
        location = self.evidence.location or self.evidence.exit
        if (not location or node != location[0]
                or (self.obs_id is not None and self.evidence.last_id != self.obs_id)
                or not pose):
            return
        entry = location[1]
        depart = self.evidence.exit[2] if self.evidence.exit else None
        on_edge = bool(depart and pose.get('src') == 'interp'
                       and self.map.edges[depart]['to'] == msg.get('next_node')
                       and msg.get('edge') == [node, msg['next_node']]
                       and msg.get('dir') == ('fwd' if self.map.dir(depart) == FWD else 'rev')
                       and self._matches_shape(msg, depart))
        if not on_edge and (pose.get('src') != 'node'
                            or (pose['x'], pose['y']) != tuple(round(v, 1) for v in self.geom.nodes[node])
                            or any(msg.get(k) is not None for k in ('next_node','edge','progress'))):
            return
        self.held_at = (node, entry)
        try:
            self.replan = recovery_path(self.map, MAP, node, entry, self.remaining, depart)
        except ValueError:
            self.reason = 'route_unavailable'
            return
        self.phase = 'REPLAN'

    def _observation(self, msg, stage):
        if (not self.sent or stage != self.release or self.phase in END + ('RECOVERY',)
                or not self.evidence.accept(msg)):
            return
        # Keep the last unambiguous landmark even while a split/turn is
        # unresolved. It is never a substitute for a current measured pose.
        if self.evidence.location:
            self.last_confirmed = self.evidence.location
        # A delayed observation must never refresh the state timestamp.
        if self.phase in ROUTE_HOLD or (self.waiting is not None and self.evidence.conflict):
            self._locate(self.last)
            return
        if self.last_seq == stage and self.last['status'] == 'MOVING' and self._camera_hold(self.last):
            return
        if self.phase == 'HOLDING' or self.evidence.conflict:
            return
        # The camera sees the stop patch before the axle reaches it. Until
        # the stopped state, only the incoming approach is confirmed.
        waypoint = self.evidence.waypoint
        if waypoint is not None:
            index = self.order['nodes'].index(waypoint)
            limit = self.release_index if self.waiting is not None else self.release_index - 1
            self.route_index = max(self.route_index, min(index, limit))

    def receiver_connection(self, online, now):
        if not online or self.online:
            self.lost_receiver()
        self.online = online
        self._online_since = now if online else None

    def lost_receiver(self):
        """Keep the reservation and identity, never reuse a pre-disconnect stop."""
        if self.phase in END:
            return
        self.phase, self.reason = 'RECOVERY', 'link_lost'
        self.received = self.waiting = None
        self.replan = self.held_at = None
        self.stops.clear()

    def start(self, text, now):
        if not self.online or self.phase == 'RECOVERY':
            raise ValueError('AGV offline')
        if self.last and 'obs_id' in self.last:
            if self.last.get('hold_ready') is not True or self.last['obs_id'] != 0:
                raise ValueError('route hold subscription or fresh receiver required')
            self.obs_id = 0
        order = super().start(text, now)
        self.phase, self.release = 'TO_' + self.releases[1], 1
        self.release_index = release_index(order['nodes'], self.releases[1], 1)
        if self.remaining[0] == order['nodes'][0]:
            self.remaining.pop(0)
        self._begin_evidence(0)
        return order

    def frame(self, now):
        packet = super().frame(now, fixed_route=False)
        row = packet['robots'][0]
        packet.update(route_check=self.route_check, replan=self.replan)
        anchor = self.last_confirmed or self.origin
        packet['last_confirmed'] = dict(node=anchor[0], entry=anchor[1]) if anchor else None
        if not self.online:
            row.update(link='OFFLINE', status=None, node=None, position=None, plan=[])
        elif self.phase == 'RECOVERY' and self.received is None:
            row.update(link='STALE', reason='awaiting_position')
        elif row['link'] == 'ONLINE':
            if self.phase == 'HOLDING':
                row.update(status='MOVING', reason='hold_requested', node=None, position=None, plan=[])
                return packet
            if self.phase in ROUTE_HOLD:
                row.update(status='ERROR', reason=self.reason[:32], node=None, position=None, plan=[])
                if self.held_at:
                    node, entry = self.held_at
                    x, y = self.geom.nodes[node]
                    th = self.geom.heading_at_end(entry)
                    if self.last.get('edge'):
                        pose = self.last['pose']
                        x, y, th = pose['x'], pose['y'], pose['th']
                    row.update(node=node, position=dict(x=x/1000, y=y/1000, yaw=th))
                return packet
            if self.phase == 'FAILED' and self.reason in ('off_route', 'nav_off_route'):
                # Preserve the last accepted input for diagnostics only.
                row.update(status='ERROR', node=None, position=None, plan=[], reason=self.reason)
                return packet
            state = self.last
            node = state['last_node']
            pose = state.get('pose')
            row.update(status=state['status'], node=node, position=None, plan=[])
            if pose:
                row['position'] = dict(x=pose['x']/1000, y=pose['y']/1000, yaw=pose.get('th'))
            if self.phase == 'RECOVERY':
                row.update(status='ERROR', reason=self.reason[:32])
            elif self.sent and self.phase not in END:
                row['plan'] = self.order['nodes'][self.route_index+1:self.release_index+1]
                if state['status'] == 'MOVING' and (pose or {}).get('src') in ('interp', 'spur'):
                    self._display_estimate(row, state)
                if self.evidence.conflict and state['status'] == 'MOVING':
                    row.update(reason='checking_route', position=None, node=None, plan=[])
        return packet

    def _display_estimate(self, row, state):
        """Animate within the observed route interval without claiming a new node."""
        route = self.order['nodes']
        start = self.route_index
        row['node'] = route[start]
        # A merge has no independent split observation in this direction.
        # Allow travel across it but not beyond the next observable landmark.
        branches = {junction for junction, _ in self.evidence.expected}
        end = self.release_index
        for i in range(start + 1, end):
            if self.map.kind(route[i]) == 'patch' or route[i] in branches:
                end = i
                break
        a, b = state['last_node'], state['next_node']
        pending = self.evidence.last_id > (state.get('obs_id') or 0)
        if not pending and (a, b) in zip(route[start:end], route[start+1:end+1]):
            return
        # Do not draw the robot on an unobserved alternative road. When
        # distance runs ahead, wait at the next landmark for a camera fix.
        index = end if not pending and a in route[end:] else start
        x, y = self.geom.nodes[route[index]]
        row['position'] = dict(x=x/1000, y=y/1000, yaw=None)

    def telemetry(self, kind, msg, now):
        if not self.online or msg['map_id'] != MAP or not msg['robot_session']:
            raise ValueError('unverified link or map')
        if self.device is not None and self.device != msg['robot_session']:
            raise ValueError('receiver changed')
        oid, seq = msg['order_id'], msg['seq']
        stage = next((i for i, o in self.orders.items() if type(seq) is int and
                      (oid, seq) == (o['order_id'], o['seq'])), None)
        if kind == 'obs':
            self._observation(msg, stage)
            return
        if kind == 'event':
            if self.phase in ROUTE_HOLD + ('HOLDING',):
                return
            if (not self.sent or stage is None or stage > self.release or msg['type'] != 'rear_clear'
                    or msg['stopped_at'] != self.releases[stage] or not msg['event_id']):
                raise ValueError('unexpected stop evidence')
            if self.phase not in END and self.phase != 'RECOVERY':
                self.stops.setdefault(stage, now)
            return
        if kind != 'state' or type(msg['ts']) not in (float, int) or not math.isfinite(msg['ts']):
            raise ValueError('invalid state timestamp')
        if self.last and msg['ts'] <= self.last['ts']:
            raise OutdatedReport('stale telemetry')
        if self.phase in END:
            return
        self._validate_position(msg, stage)
        # Only intervals between reports are comparable across clocks.
        offset = now - msg['ts']
        lag = max(0., offset - self._clock_offset) if self._clock_offset is not None else 0.
        if msg.get('error') in ('link_lost', 'event_unconfirmed') and self.phase != 'RECOVERY':
            self.lost_receiver()
        if self.phase == 'RECOVERY':
            if self._online_since is not None and now - lag < self._online_since:
                raise OutdatedReport('sample predates reconnection')
            self._check_recovery_position(msg, stage)
            self.reason = msg.get('error') or 'link_lost'
        elif self.sent and (msg.get('task') is not None or (
                self.last_seq == self.release and (self.last or {}).get('task') is not None)):
            self._accept_preparation(msg, stage, now)
        elif not self._route_hold(msg, stage):
            self._accept_state(msg, stage, now)
        # The device clock and PC monotonic clock have different origins.
        # Excess delay above this session's fastest delivery counts as age,
        # so a backlog cannot make an old WAITING/IDLE sample fresh again.
        if self._clock_offset is None or offset < self._clock_offset:
            self._clock_offset = offset
        self.device, self.last = msg['robot_session'], msg
        self.received = now - lag

    def _accept_preparation(self, msg, stage, now):
        """Only a matching, completed return to drive pose can finish a slot order."""
        if stage is None or not max(1, self.last_seq) <= stage <= self.release:
            raise ValueError('preparation order mismatch')
        order = self.orders[stage]
        action, target = order['action_at_end'], order['nodes'][-1]
        pose, task = msg.get('pose') or {}, msg.get('task') or {}
        phase = task.get('phase')
        if (action['type'] != 'prepare_pick' or self.releases[stage] != target
                or self.phase in ROUTE_HOLD or (self.phase == 'HOLDING' and phase != 'pose_failed')
                or msg['released_until'] != target or msg['last_node'] != target
                or msg['robot_session'] != action['robot_session']
                or msg['edge'] is not None or msg['next_node'] is not None
                or msg.get('progress') is not None or pose.get('src') != 'node'
                or (pose['x'], pose['y']) != tuple(round(v, 1) for v in self.geom.nodes[target])
                or msg.get('hold_ready') is not True or type(msg.get('obs_id')) is not int
                or msg['obs_id'] < (self.obs_id or 0) or self.evidence.conflict):
            raise ValueError('unconfirmed stop for preparation')
        statuses = {'positioning': 'WORKING', 'returning': 'WORKING',
                    'drive_ready': 'IDLE', 'pose_failed': 'ERROR'}
        if (msg['carrying'] is not None or msg['rejected'] is not None
                or phase not in statuses or msg['status'] != statuses[phase]
                or type(task.get('slot')) is not int
                or task != dict(action='prepare_pick', shelf=action['shelf'], slot=action['slot'], phase=phase)
                or (phase != 'pose_failed' and msg['error'] is not None)):
            raise ValueError('invalid preparation state or target')
        if stage != self.release:
            # The last periodic idle report may cross a new outbound order.
            # It must not refresh telemetry or count as proof for the next leg.
            if (stage == self.last_seq and phase == 'drive_ready' and task == self.last['task']
                    and msg['obs_id'] == self.obs_id):
                raise OutdatedReport('previous preparation complete')
            raise ValueError('previous preparation still active')
        if self.last_seq == stage:
            previous = (self.last.get('task') or {}).get('phase')
            if ((previous == 'returning' and phase == 'positioning')
                    or (previous == 'drive_ready' and phase != 'drive_ready')):
                raise ValueError('preparation phase regressed')
        if phase == 'pose_failed':
            if not isinstance(msg['error'], str) or not msg['error']:
                raise ValueError('missing preparation failure reason')
            self.phase, self.reason, self.waiting = 'FAILED', msg['error'][:180], None
        elif phase == 'drive_ready' and self.waiting is None:
            # tick() also requires rear_clear and the matching observation count.
            self.waiting = now
            self.route_index = self.release_index
        self.obs_id, self.last_seq = msg['obs_id'], stage

    def _validate_position(self, msg, stage):
        # Validate before committing obs_id. A broken display sample must
        # not prevent the next valid observation or overwrite stop evidence.
        display = (msg['status'] == 'MOVING' and msg.get('error') is None
                   and self.phase not in ROUTE_HOLD + ('HOLDING', 'RECOVERY')
                   and self._active_report(msg, stage) and _estimated(msg))
        if display and (stage in self.stops or self.waiting is not None):
            raise ValueError('motion after stop or outside active release')
        pose = msg.get('pose')
        if pose and (not all(type(pose.get(k)) in (float, int) and math.isfinite(pose[k]) for k in ('x','y'))
                     or (pose.get('th') is not None and
                         (type(pose['th']) not in (float, int) or not -180 <= pose['th'] <= 180))):
            if display:
                raise InvalidProjection('invalid projection coordinates')
            raise ValueError('invalid pose')
        if display:
            self._validate_projection(msg)

    def _check_recovery_position(self, msg, stage):
        """Only update the twin. Never advance the route or infer a stop."""
        if (not self.device or msg.get('rejected')
                or msg.get('error') not in (None, 'link_lost', 'event_unconfirmed')
                or msg.get('carrying') is not None or msg.get('task') is not None
                or msg.get('status') not in ('IDLE', 'WAITING', 'ERROR', 'MOVING')):
            raise ValueError('unverified recovery state')
        if self.sent:
            if stage != self.release or msg['released_until'] != self.releases[stage]:
                raise ValueError('recovery order mismatch')
            path = self.order['nodes'][:self.release_index + 1]
        else:
            if not self.origin or any(msg[k] is not None for k in ('order_id','seq','released_until')):
                raise ValueError('unexpected recovery order')
            path = [self.origin[0]]
        node, nxt, edge = msg['last_node'], msg['next_node'], msg['edge']
        pose = msg.get('pose')
        if not pose or node not in path:
            raise ValueError('missing or off-route recovery position')
        if edge is None:
            if (nxt is not None or msg.get('progress') is not None
                    or pose.get('src') not in ('start', 'node')
                    or (pose['x'], pose['y']) != tuple(round(v, 1) for v in self.geom.nodes[node])):
                raise ValueError('invalid recovery node')
            return
        if edge != [node, nxt] or (node, nxt) not in zip(path, path[1:]):
            raise ValueError('unreleased recovery segment')
        if self.map.spur_parent(node) == nxt:
            eid = self.map.entry_at(node)['id'] + '~r'
            if pose.get('src') == 'spur' and self._matches_shape(msg, eid):
                return
        elif pose.get('src') == 'interp':
            for eid in self.map.edges_out_of(node):
                e = self.map.edges[eid]
                if (e['to'] == nxt and msg.get('dir') == ('fwd' if e['dir'] == FWD else 'rev')
                        and self._matches_shape(msg, eid)):
                    return
        raise ValueError('invalid recovery coordinates')

    def _forward_estimate(self, msg):
        """Check LinkController._walk's rounded interpolation on the directed map."""
        if (msg.get('dir') != 'fwd' or not msg['edge']
                or (msg.get('pose') or {}).get('src') != 'interp'):
            return False
        for eid in self.map.out.get(msg['last_node'], []):
            edge = self.map.edges[eid]
            if edge['to'] != msg['next_node'] or edge['dir'] != FWD:
                continue
            if self._matches_shape(msg, eid):
                return True
        return False

    def _validate_projection(self, msg):
        """Validate the wire geometry, not which road the robot actually took."""
        a, b = msg['last_node'], msg['next_node']
        if msg['pose']['src'] == 'spur':
            if (self.map.spur_parent(a) == b and b is not None and msg['edge'] == [a, b]
                    and self._matches_shape(msg, self.map.entry_at(a)['id'] + '~r')):
                return
            raise InvalidProjection('invalid spur projection')
        if msg['edge'] == [a, b] and a in self.map.nodes:
            for eid in self.map.edges_out_of(a):
                if (self.map.edges[eid]['to'] == b
                        and msg.get('dir') == ('fwd' if self.map.dir(eid) == FWD else 'rev')
                        and self._matches_shape(msg, eid, approach=True)):
                    return
        raise InvalidProjection('invalid projection')

    def _matches_shape(self, msg, eid, *, approach=False):
        pose, p = msg['pose'], msg.get('progress')
        shape = self.geom.shape(eid)
        if (not shape or type(p) not in (float, int) or not 0 <= p <= 1
                or type(pose.get('th')) not in (float, int) or not -180 <= pose['th'] <= 180):
            return False
        # Progress rounds to .001, coordinates to .1 mm. Near a polyline
        # vertex either adjacent segment can supply the heading.
        length = sum(math.dist(a, b) for a, b in zip(shape, shape[1:]))
        x, y, th = self.geom.along(eid, p)
        if approach and p == 0:
            # _walk clamps negative progress to zero, but still sends the
            # axle position behind the detected patch on the start tangent.
            heading = self.geom.heading_at_start(eid)
            c, s = math.cos(math.radians(heading)), math.sin(math.radians(heading))
            dx, dy = pose['x'] - x, pose['y'] - y
            if dx*c + dy*s < 0:
                return ((round(heading, 1) - pose['th']) % 360 == 0
                        and abs(dy*c - dx*s) <= math.hypot(.05, .05))
        if math.hypot(pose['x'] - x, pose['y'] - y) > length * .0005 + math.hypot(.05, .05):
            return False
        headings = (th, self.geom.along(eid, p - .0005)[2], self.geom.along(eid, p + .0005)[2])
        return any((round(h, 1) - pose['th']) % 360 == 0 for h in headings)

    def _arrival_conflict(self, msg, stage):
        """Reject explicit contradictions even from an older receiver.

        At a mainline patch the route direction continues through the stop.
        A turn for the next leg happens after release. Spur exits, parking
        and junction pivots need not preserve a mainline direction.
        """
        node = self.releases[stage]
        if msg['last_node'] != node:
            return False
        if msg['status'] in ('WAITING', 'IDLE') and (msg.get('pose') or {}).get('src') == 'interp':
            return True
        direction = msg.get('dir')
        if direction is None or self.map.kind(node) != 'patch':
            return False
        # plan_trip splits repeated visits into distinct, simple orders.
        nodes = self.orders[stage]['nodes']
        previous = nodes[nodes.index(node) - 1]
        incoming = [e for e in self.map.edges_into(node) if self.map.edges[e]['from'] == previous]
        return bool(incoming) and all(
            direction != ('fwd' if self.map.dir(e) == FWD else 'rev') for e in incoming)

    def _braking_continuation(self, msg, stage):
        """At the stop patch the navigator names the next map edge before the axle stops."""
        node, nxt = self.releases[stage], msg['next_node']
        number = msg.get('obs_id')
        if (msg.get('braking_at') != node or self.map.kind(node) != 'patch'
                or msg['edge'] != [node, nxt] or msg.get('pose') is not None
                or stage in self.stops or self.waiting is not None
                or not number or number < self.evidence.last_id or self.evidence.conflict):
            return False
        # _camera_hold checks the matching observation in either arrival order.
        # Do not allow a reverse edge, a spur, or an arbitrary next node.
        previous = self.order['nodes'][self.release_index - 1]
        incoming = [e for e in self.map.edges_into(node) if self.map.edges[e]['from'] == previous]
        if len(incoming) != 1:
            return False
        entry = incoming[0]
        if msg.get('dir') != ('fwd' if self.map.dir(entry) == FWD else 'rev'):
            return False
        exits = self.map.next_edges(entry)
        return len(exits) == 1 and self.map.edges[exits[0]]['to'] == nxt

    def _route_conflict(self):
        # Older receivers without a hold subscription cannot be stopped by
        # a scoped request. Preserve their existing fail-closed path.
        if self.obs_id is None:
            self.phase, self.reason = 'FAILED', 'off_route'
            raise ValueError(self.reason)
        # A contradictory heading alone cannot override the last camera fix.
        self.hold('route_conflict')

    def _accept_state(self, msg, stage, now):
        status = msg['status']
        error = msg['error'] or msg['rejected']
        if error or status == 'ERROR':
            if self.sent and self.obs_id is not None:
                # Only _route_hold can accept a stopped/error report after
                # matching the active order, release and payload.
                raise ValueError('unverified receiver error')
            self.phase, self.reason = 'FAILED', str(error or 'receiver error')[:180]
            return
        if msg['carrying'] is not None or msg['task'] is not None:
            raise ValueError('unexpected cargo or task')
        if msg['order_id'] is None and msg['seq'] is None and self.last_seq == 0:
            node = msg['last_node']
            pose = msg.get('pose')
            if (status != 'IDLE' or msg['edge'] is not None or msg['next_node'] is not None
                    or not pose or pose.get('src') not in ('start', 'node')):
                raise ValueError('expected a stationary node')
            entry = start_edge(self.map, self.geom, node, pose)
            if self.origin is None:
                self.origin = (node, entry)
                if self.targets:
                    try:
                        self.prepare(self.targets)
                    except ValueError:
                        self.origin = None
                        raise
                self.phase = 'READY'
            elif self.origin != (node, entry):
                raise ValueError('receiver start changed')
            return
        if (not self.sent or stage is None or not max(1, self.last_seq) <= stage <= self.release
                or msg['released_until'] != self.releases[stage]):
            raise ValueError('order mismatch')
        if status == 'MOVING' and stage != self.release:
            raise ValueError('previous leg still moving')
        if status == 'MOVING' and _estimated(msg):
            self.last_seq = stage
            return
        if status == 'MOVING' and msg.get('progress') is not None:
            raise ValueError('invalid projection source')
        if self._arrival_conflict(msg, stage):
            self.stops.pop(stage, None)
            self.waiting = None
            return self._route_conflict()
        if status == 'MOVING':
            route = self.order['nodes'][:self.release_index + 1]
            last, nxt, edge = msg['last_node'], msg['next_node'], msg['edge']
            if last == self.releases[stage] and nxt is not None:
                if not self._braking_continuation(msg, stage):
                    return self._route_conflict()
                # Still approaching. Neither arrival nor a grant to use the exit.
                self.last_seq = stage
                return
            # Only non-interpolated reports remain, including a pivot with no edge.
            index = route.index(last) if last in route else None
            valid = (index is not None and (nxt is None or route[index+1:index+2] == [nxt])
                     and (edge is None or (nxt is not None and edge == [last, nxt])))
            if not valid or index < self.route_index:
                return self._route_conflict()
            if (msg.get('pose') or {}).get('src') != 'spur':
                self.route_index = index
            self.last_seq = stage
            self.waiting = None
            return
        final = self.orders[stage]['nodes'][-1] == self.releases[stage]
        if final and self.orders[stage]['action_at_end']['type'] == 'prepare_pick':
            raise ValueError('missing preparation result')
        if (status != ('IDLE' if final else 'WAITING')
                or msg['last_node'] != self.releases[stage] or msg['edge'] is not None
                or msg['next_node'] is not None):
            raise ValueError('unexpected hold')
        self.last_seq = stage
        if stage == self.release and self.waiting is None:
            if self.obs_id is None or self.evidence.confirms(self.releases[stage], self.obs_id):
                self.route_index = self.release_index
            self.waiting = now


class ChargeService(Service):
    # Single-trip callers retain their original end-of-session watchdogs.
    persistent = False

    def __init__(self, folder, session):
        settings = Path(folder) / 'session.json'
        config = json.loads(settings.read_text('utf8')) if settings.is_file() else {}
        super().__init__(folder, session, mission=ChargeMission(session, config.get('stops')))
        self.base = 'agv/physical-1/'
        self.broker = None
        self._monitor = None

    def stop(self, reason):
        # Emergency disconnect. Normal navigation errors use request_hold.
        with self.lock:
            if self.m.phase not in END:
                self.m.phase, self.m.reason = 'STOP', reason
            if self.broker is not None and self.broker.poll() is None:
                self.broker.terminate()
            self.link = False

    def _publish_hold(self):
        # Always derive authority from the confirmed session and the order
        # we issued. A malformed or foreign report must never pick its scope.
        m = self.m
        scope = {key: m.order[key] for key in ('map_id', 'order_id', 'seq')}
        scope['robot_session'] = m.device
        if self.link and m.online and m.obs_id is not None:
            try:
                if self.client.publish(self.base+'hold', json.dumps(scope), qos=1, retain=False).rc == 0:
                    return
            except (OSError, ValueError, RuntimeError):
                pass
        # Without a hold channel, disconnect is the receiver's last interlock.
        self.stop('route hold publish failed')

    def request_hold(self, reason):
        """Stop the active release once, without ending the supervision session."""
        with self.lock:
            m = self.m
            if not m.sent or m.phase in END + ROUTE_HOLD + ('RECOVERY', 'HOLDING'):
                return
            m.hold(reason)
            self._publish_hold()

    def _fault(self, reason):
        if self.persistent:
            self.request_hold(reason)
        else:
            self.stop(reason)

    def receive(self, kind, data, now):
        with self.lock:
            if kind == 'conn':
                if data not in ('online', 'offline'):
                    raise ValueError('unexpected connection')
                self.m.receiver_connection(data == 'online', now)
                return
            if not self.m.online:
                # The state publisher can race the online announcement.
                return
            before = self.m.phase
            try:
                self.m.telemetry(kind, data, now)
            except (OutdatedReport, InvalidProjection):
                return
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
                if self.m.phase == 'RECOVERY':
                    # Never show a previous pose as a fresh recovery sample.
                    self.m.received = None
                    return
                if not self.persistent:
                    raise
                self.request_hold('invalid telemetry: '+str(exc)[:100])
                return
            if self.m.phase == 'HOLDING' and before != 'HOLDING':
                self._publish_hold()
            with (self.folder / 'progress.jsonl').open('a', encoding='utf8') as stream:
                stream.write(json.dumps([kind, data]) + '\n')
            if kind == 'obs' or self.m.phase != before:
                with (self.folder / 'route.jsonl').open('a', encoding='utf8') as stream:
                    stream.write(json.dumps(dict(received=now, phase=self.m.phase,
                        route_check=self.m.route_check, replan=self.m.replan)) + '\n')

    def connect(self, host, port):
        exe = getattr(self, 'broker_path', None) or Path(__file__).resolve().parents[1] / '.venv/mqtt-tools/mosquitto.exe'
        if self.broker is not None and self.broker.poll() is None:
            raise RuntimeError('session broker already running')
        with (self.folder / 'broker.log').open('ab' if self.persistent else 'xb') as log:
            self.broker = subprocess.Popen([str(exe), '-c', 'mosquitto.conf'], cwd=self.folder,
                stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        time.sleep(.8)
        if self.broker.poll() is not None:
            raise RuntimeError('session broker unavailable')
        cl = self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
            client_id='pc-'+self.m.session, reconnect_on_failure=False)
        cl.tls_set(*(str(self.folder/n) for n in ('ca.crt', 'server.crt', 'server.key')))

        topics = ('conn', 'event', 'state', 'obs')

        def connected(c, u, flags, code, props):
            if code == 0:
                c.subscribe([(self.base+k, 1) for k in topics])

        def subscribed(c, u, mid, codes, props):
            self.link = len(codes) == len(topics) and all(code == 1 for code in codes)

        def message(c, u, msg):
            if msg.retain or msg.dup:
                return
            try:
                k = msg.topic[len(self.base):]
                self.receive(k, msg.payload.decode() if k == 'conn' else json.loads(msg.payload),
                             time.monotonic())
            except (ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
                self._fault('invalid telemetry: '+str(exc)[:100])

        def disconnected(c, *_):
            with self.lock:
                if c is self.client:
                    self.stop('broker disconnected')

        cl.on_connect, cl.on_subscribe, cl.on_message = connected, subscribed, message
        cl.on_disconnect = disconnected
        cl.connect(host, port, keepalive=6)
        cl.loop_start()
        if self._monitor is None or not self._monitor.is_alive():
            self._monitor = threading.Thread(target=self.monitor, daemon=True)
            self._monitor.start()

    def _final_stop_ready(self):
        """Extra stop evidence required by services that allow a new order."""
        return True

    def tick(self, now):
        m = self.m
        if not m.sent or m.phase in END:
            return
        if (self.folder/'STOP').exists():
            self.stop('operator stop')
            return
        if not self.link:
            self.stop('lost broker')
            return
        if not self.watching(now):
            self._fault('stale editor feed')
            return
        deadline = self.started + 90.
        stopped = m.stops.get(m.release)
        if (stopped is not None and stopped <= deadline
                and m.order['action_at_end']['type'] == 'prepare_pick'):
            deadline = stopped + PREPARATION_TIMEOUT
        if now > deadline:
            self._fault('trip deadline')
            return
        # A report gap is not an MQTT disconnect. Preserve the existing
        # release, withhold both the next order and completion until fresh.
        if (not m.online or m.phase in ROUTE_HOLD + ('HOLDING','RECOVERY') or m.received is None
                or now - m.received >= .5):
            return
        if m.waiting is None or m.release not in m.stops or m.last_seq != m.release:
            return
        if ((m.obs_id is not None or m.evidence.last_id)
                and not m.evidence.confirms(m.releases[m.release], m.obs_id)):
            return
        if m.release == len(m.releases):
            if self._final_stop_ready():
                m.phase = 'DONE'
        elif now - max(m.waiting, m.stops[m.release]) >= 1:
            index = m.release + 1
            order = m.orders[index]
            validate_field_robot_order(order)
            payload = json.dumps(order, separators=(',', ':'))
            with (self.order_folder/('release-%d.json' % index)).open('x', encoding='utf8') as f:
                f.write(payload)
            m.advance_release(index)
            if self.client.publish(self.base+'order', payload, qos=1, retain=False).rc != 0:
                self._fault('next release uncertain')

    def monitor(self):
        while self.running:
            with self.lock:
                try:
                    self.tick(time.monotonic())
                except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                    self._fault(str(exc)[:100])
            time.sleep(.05)


if __name__ == '__main__':
    from server.field_station import main
    main()
