"""Long-lived supervision of one empty physical AGV, with separate stop and shutdown."""
import argparse
import copy
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time

from agv.nav.navmap import FWD
from server.charge_trip import ChargeMission, ChargeService, plan_trip
from server.empty_trip import make_app


# One supervised inward departure, followed by a single empty mainline release.
D08_ROUTE = ('D08', 'N08', 'N06', 'J06', 'J07', 'N03')


class FieldStation(ChargeService):
    persistent = True

    def __init__(self, folder, session, *, choose=False, slot='01'):
        super().__init__(folder, session, slot=slot)
        self.choose = choose
        self.defaults = self.m.targets
        if choose:
            self.m.targets = self.m.remaining = []
        self.shutdown_requested = threading.Event()
        self.retired = set()
        self.last_phase = None
        self.view = None

    def operator_stop(self):
        self.request_hold('operator stop')

    def _reset(self, *, select_journal=False):
        # A new session cannot accept reports, proofs or orders from the old one.
        if self.m.online or not self.link:
            raise ValueError('reset requires an offline receiver and connected broker')
        new = ChargeMission(secrets.token_hex(8), None if self.choose else self.defaults, slot=self.m.slot)
        if self.choose:
            new.targets = new.remaining = []
        else:
            new.command = self.m.command
        directory = self.folder / new.session
        if new.session in (self.m.session, getattr(self, 'config', {}).get('session')):
            raise ValueError('order session collision')
        directory.mkdir(mode=0o700)
        if select_journal:
            # Operator readiness uses the original station identity and a
            # fresh order journal. Commit the pointer before retiring anything.
            pending = None
            try:
                with tempfile.NamedTemporaryFile(dir=self.folder, mode='w', encoding='ascii',
                                                  delete=False) as stream:
                    pending = Path(stream.name)
                    json.dump(dict(previous=self.config['session'], session=new.session), stream)
                os.replace(pending, self.folder / 'west-session.json')
            except OSError:
                if pending is not None:
                    pending.unlink(missing_ok=True)
                directory.rmdir()
                raise
        if self.m.device:
            self.retired.add(self.m.device)
        self.m, self.order_folder, self.started = new, directory, None
        self.last_phase = None
        return {'phase':new.phase}

    def next_mission(self, previous_session, *, confirmed, stop_commanded):
        """Rotate a completed physical-2 order, never its broker or safety key.

        The web bridge must match the prior stop result to its receiver trial.
        A new mission starts offline and requires its own fresh position report.
        """
        with self.lock:
            m, cfg = self.m, getattr(self, 'config', {})
            if (confirmed is not True or stop_commanded is not True
                    or previous_session != m.session or not self.running
                    or self.shutdown_requested.is_set() or not self.choose
                    or m.slot != '02' or cfg.get('slot') != '02' or cfg.get('robot_id') != 'physical-2'
                    or cfg.get('editor_port') != 8790 or 'stops' in cfg or not cfg.get('session')
                    or not m.sent or not m.device or m.online or not self.link
                    or m.phase not in ('PARKED', 'RECOVERY', 'FAILED', 'ABORT')
                    or (m.order or {}).get('order_id') != previous_session+'-transit'
                    or any(p.exists() or p.is_symlink()
                           for p in (self.folder / 'STOP', self.order_folder / 'STOP'))):
                raise ValueError('previous order must be stopped and confirmed offline')
            pointer = self.folder / 'west-session.json'
            config = self.folder / 'session.json'
            if (self.folder.resolve(strict=True) != self.folder
                    or self.order_folder.resolve(strict=True) != self.order_folder
                    or config.is_symlink() or config.stat().st_size > 4096
                    or cfg != json.loads(config.read_bytes()) or pointer.is_symlink()):
                raise ValueError('station binding changed')
            original = cfg['session']
            if previous_session == original:
                if self.order_folder != self.folder or pointer.exists():
                    raise ValueError('unexpected order journal')
            elif (self.order_folder != self.folder / previous_session or pointer.stat().st_size > 4096
                  or json.loads(pointer.read_bytes()) != dict(previous=original, session=previous_session)):
                raise ValueError('stale order journal')
            self._reset(select_journal=True)
            return self.m.session

    def _record(self, kind, data, now, accepted):
        row = self.m.frame(now)['robots'][self.m.robot_index]
        record = dict(received=now, wall=time.time(), kind=kind, data=data,
                      phase=self.m.phase, accepted=accepted, age=row['age'], link=row['link'],
                      status=row['status'], row=row, server_reason=self.m.reason)
        with (self.order_folder/'arrivals.jsonl').open('a',encoding='utf8') as f:
            print(json.dumps(record),file=f)

    def receive(self, kind, data, now):
        with self.lock:
            if isinstance(data,dict) and data.get('robot_session') in self.retired:
                return
            m = self.m
            if (m.phase == 'PARKED' and kind == 'state' and isinstance(data,dict)
                    and data.get('status') == 'MOVING' and data.get('ts',0) > m.last['ts']):
                self.request_hold('unexpected motion after stop')
            super().receive(kind, data, now)
            self._record(kind, data, now, kind != 'state' or m.last is data)

    def tick(self, now):
        m = self.m
        if (self.folder/'STOP').exists() and self.link:
            self.stop('emergency stop')
        if m.phase != 'PARKED':
            super().tick(now)
        if m.phase == 'DONE':
            m.phase = 'PARKED'
        if m.phase != self.last_phase:
            self._record('phase', {}, now, True)
            self.last_phase = m.phase

    def submit(self, text):
        with self.lock:
            if text == '서버 종료':
                self.operator_stop()
                self.shutdown_requested.set()
                return {'phase':self.m.phase, 'shutdown':True}
            if self.shutdown_requested.is_set() or (self.folder/'STOP').exists():
                raise ValueError('station closing or emergency stop')
            if text == '초기화':
                return self._reset()
            now = time.monotonic()
            m, s = self.m, self.m.last or {}
            if (not self.link or not self.watching(now) or not m.online or m.received is None
                    or not 0 <= now-m.received < .5 or s.get('status') != 'IDLE'
                    or s.get('hold_ready') is not True or type(s.get('obs_id')) is not int
                    or s.get('error') or s.get('rejected') or s.get('task') is not None
                    or s.get('carrying') is not None):
                raise ValueError('fresh idle receiver and supervision required')
            if not self.choose:
                return self._first(text, now)
            cmd = text.split()
            if (len(cmd) not in (2,3) or cmd[0] != '이동'
                    or cmd[1] not in m.map.nodes or m.map.kind(cmd[1]) != 'patch'):
                raise ValueError('expected a mapped patch destination')
            if not m.sent:
                if len(cmd) != 2 or m.phase != 'READY' or s['obs_id'] != 0:
                    raise ValueError('fresh start required')
                inward = m.slot == '02' and m.origin and m.origin[0] == 'D08'
                if inward and (cmd[1] != D08_ROUTE[-1] or m.origin[1] != m.map.entry_at('D08')['id']
                               or s.get('last_node') != 'D08' or 'dir' not in s or s['dir'] is not None
                               or (s.get('pose') or {}).get('src') != 'start'):
                    raise ValueError('D08 requires an inward start and the N03 release')
                m.prepare([cmd[1]])
                if inward and (len(m.orders) != 1 or tuple(m.order['nodes']) != D08_ROUTE
                               or m.order['released_until'] != 'N03' or m.order['action_at_end'] != {'type':'none'}):
                    raise ValueError('unexpected D08 release')
                m.command = '이동'
                return self._first('이동', now)
            if m.phase != 'PARKED' or len(cmd) != 3 or cmd[2] != m.order['order_id']:
                raise ValueError('confirmed stop and matching previous order required')
            return self._continue(s, cmd[1], now)

    def _first(self, text, now):
        # start() consumes the release and may pop an initial destination.
        # Commit that state only after the outbound order has been recorded.
        pending = copy.copy(self.m)
        pending.remaining = list(self.m.remaining)
        order = pending.start(text, now)
        payload = json.dumps(order,separators=(',',':'))
        with (self.order_folder/'submitted.json').open('x',encoding='utf8') as f:
            f.write(payload)
        self.m = pending
        self._publish_order(payload, now)
        return order

    def _continue(self, s, target, now):
        m = self.m
        node = m.releases[m.release]
        rc = m.route_check or {}
        entry = rc.get('entry')
        if (m.waiting is None or m.release not in m.stops or s['last_node'] != node
                or s['order_id'] != m.order['order_id'] or s['obs_id'] != m.evidence.last_id
                or not m.evidence.confirms(node,s['obs_id']) or rc.get('verdict') != 'verified'
                or rc.get('patch') != node or not entry or m.evidence.location != (node,entry)
                or s.get('dir') != ('fwd' if m.map.dir(entry) == FWD else 'rev')
                or (s.get('pose') or {}).get('src') != 'node'
                or (s['pose']['x'],s['pose']['y']) != m.geom.nodes[node]):
            raise ValueError('unproved origin')
        plans = plan_trip(secrets.token_hex(8),node,entry,[target])
        if len(plans) != 1 or plans[1]['released_until'] != target:
            raise ValueError('continuation needs a new receiver session')
        order = plans[1]
        i = m.release + 1
        payload = json.dumps(order,separators=(',',':'))
        with (self.order_folder/('order-%d.json'%i)).open('x',encoding='utf8') as f:
            f.write(payload)
        m.orders[i], m.releases[i] = order, target
        m.advance_release(i)
        m.targets, m.remaining = [target], [target]
        self._publish_order(payload, now)
        return order

    def _publish_order(self, payload, now):
        self.started = now
        try:
            if self.client.publish(self.base+'order',payload,qos=1,retain=False).rc != 0:
                raise ValueError('publish uncertain')
        except (OSError, RuntimeError, ValueError) as exc:
            self.request_hold('publish uncertain')
            raise ValueError('publish uncertain') from exc

    def observe(self):
        # Same read-only WebSocket consumer used by the Unreal project.
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'AGV-editor/Content/Python'))
        try:
            from v3_feed import Feed
        finally:
            sys.path.pop(0)
        port = json.loads((self.folder/'session.json').read_bytes())['editor_port']
        self.view = Feed('PHYSICAL',port)
        self.view.start()
        threading.Thread(target=self._audit_feed,daemon=True).start()

    def _audit_feed(self):
        last = None
        while self.running:
            with self.lock:
                m = self.m
                if m.sent and m.phase not in ('PARKED','STOP','FAILED','RECOVERY','LOCATING','REPLAN'):
                    packet = self.view.latest(time.monotonic())
                    if not packet or time.time()-packet['sent_at'] > .6:
                        self.request_hold('stale editor feed')
                    elif packet['sent_at'] != last:
                        try:
                            with (self.order_folder/'editor.jsonl').open('a',encoding='utf8') as stream:
                                print(json.dumps(packet),file=stream)
                            last = packet['sent_at']
                        except OSError:
                            self.request_hold('editor log unavailable')
            time.sleep(.04)


def guard_broker(process):
    import ctypes
    from ctypes import wintypes
    # Keep the only, non-inheritable job handle in this process. Windows
    # terminates its dedicated broker even if the PC service crashes.
    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                    ("flags", wintypes.DWORD), ("min_ws", ctypes.c_size_t),
                    ("max_ws", ctypes.c_size_t), ("count", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]

    class Limits(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_ulonglong * 6),
                    ("memory", ctypes.c_size_t * 4)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = Limits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        if (not k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                or not k.AssignProcessToJobObject(job, int(process._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
    except BaseException:
        k.CloseHandle(job)
        raise
    return job


def main():
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument('--folder',type=Path,required=True)
    parser.add_argument('--choose',action='store_true',help='await an explicit patch for each order')
    parser.add_argument('--observe',action='store_true',help='record the Unreal editor feed')
    args = parser.parse_args()
    cfg = json.loads((args.folder/'session.json').read_bytes())
    if (args.folder/'submitted.json').exists() or (args.choose and cfg.get('stops')):
        parser.error('use a fresh station and a single destination selection mode')
    if not os.environ.get('AGV_OBSERVATION_API_TOKEN'):
        if not args.observe:
            parser.error('set AGV_OBSERVATION_API_TOKEN for the external editor')
        os.environ['AGV_OBSERVATION_API_TOKEN'] = secrets.token_hex(32)
    station = FieldStation(args.folder,cfg['session'],choose=args.choose)
    with (args.folder/'local.key').open('x',encoding='ascii') as token:
        token.write(secrets.token_hex(32))
    port = cfg['editor_port']
    server = uvicorn.Server(uvicorn.Config(make_app(station,port),host='127.0.0.1',port=port,
                                             proxy_headers=False, access_log=False))
    def shutdown():
        station.shutdown_requested.wait()
        server.should_exit = True
    try:
        station.connect(cfg['host'],cfg['port'])
        if os.name == 'nt':
            station.broker_job = guard_broker(station.broker)
        if args.observe:
            station.observe()
        threading.Thread(target=shutdown,daemon=True).start()
        server.run()
    finally:
        station.running = False
        if station.view:
            station.view.stop()
        station.stop('server shutdown')
        if station.client:
            station.client.disconnect()
            station.client.loop_stop()


if __name__ == '__main__':
    main()
