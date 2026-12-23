"""One local browser session with fresh, individually supervised Jetson orders.

SSH carries the stationary inspection request, configuration and final evidence.
Only TeamServe can issue an order. A reconnect never repeats an inspection or order.
"""
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

from . import probe, renew_pair
from .active_station import active_folder
from .post_view import save_photo
from .station_receiver import command
from .transit_setup import _directory, read, require
from .trial_console import save_result
from .trial_log import read_evidence, record


class History:
    def __init__(self, path, session):
        self.path=path
        self.session=session
        self.lock=threading.Lock()
        self.rows=deque(maxlen=100)
        if path.is_symlink() or path.parent.resolve()!=path.parent:
            raise ValueError('잘못된 작업 로그 경로')
        if path.exists():
            with path.open('rb') as stream:
                stream.seek(max(0,stream.seek(0,2)-200000))
                for line in stream:
                    try:
                        row=json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row,dict) and all(isinstance(row.get(k),str) for k in
                                                   ('ts','kind','message','session')):
                        self.rows.append(row)

    def write(self,kind,message):
        row=dict(ts=datetime.now().astimezone().isoformat(timespec='milliseconds'),
                 session=self.session,kind=kind,message=message)
        with self.lock:
            with self.path.open('a+b') as out:
                if out.seek(0,2):
                    out.seek(-1,2)
                    if out.read(1)!=b'\n':
                        out.write(b'\n')
                out.write((json.dumps(row,ensure_ascii=False)+'\n').encode('utf8'))
            self.rows.append(row)
        return row

    def snapshot(self):
        with self.lock:
            return list(self.rows)


class WebBridge:
    def __init__(self,ticket,folder,auth=None):
        self.ticket,self.root,self.folder=ticket,_directory(ticket),folder
        require(active_folder(self.root)==folder,'관제 폴더 확인 필요')
        self.session=json.loads(read(folder/'session.json'))['session']
        self.journal=History(probe.STATE/'drive-history.jsonl',self.session)
        self.auth=auth
        self.lock=threading.RLock()
        self.closed=threading.Event()
        self.state,self.message='connecting','Jetson 로그인 대기'
        self.child=self.worker=self.station=None
        self.approved=self.armed=self.accepted=self.result=False
        self.idle_trial=None
        self.order_folder=folder
        self.seen=set()
        self.pending=False
        self.twin_log=None
        self.outbox=queue.SimpleQueue()
        self.observer=None
        self.planned_route=('N06','J06','J07','N03')
        self.origin,self.entry,self.destination='N06','E6','N03'
        self.mapped=False

    def bind_log(self,store):
        # Only this run's isolated operation log is served by Unreal's /logs.
        path=self.folder/'station-02'/'routes.sqlite3'
        require(store.source=='live' and store.path==path and path.resolve(strict=True)==path,
                '주행 세션과 Unreal 작업 기록이 일치하지 않습니다.')
        self.twin_log=store

    def log(self,kind,message):
        row=self.journal.write(kind,message)
        if self.twin_log and kind in ('move','running','progress','motion','stop','stopped','parked','reason','error'):
            # MQTT and emergency hold must never wait for a SQLite write lock.
            self.outbox.put((row,uuid.uuid4().hex,self.destination))

    def _flush_twin(self):
        while not self.outbox.empty():
            row,event,target=self.outbox.get_nowait()
            store=self.twin_log
            try:
                with closing(sqlite3.connect(store.path.as_uri()+'?mode=rw',uri=True,timeout=.4)) as db, db:
                    db.execute('''INSERT INTO operation_logs
                        (event_id,timestamp,run_id,agv_id,event_type,target_node,source,message,elapsed)
                        VALUES (?,?,?,'AGV_02',?,?,'physical_observation',?,?)''',
                        ('field02:'+event,row['ts'],row['session'],
                         'MOVE' if row['kind']=='motion' else 'ACTION',target,row['message'],
                         round(store.monotonic()-store.started,3)))
            except (sqlite3.Error,OSError):
                self.journal.write('journal','Unreal 작업 기록 반영 실패 · 관제 이력에 보존됨')

    def history(self):
        return self.journal.snapshot()

    def status(self):
        with self.lock:
            return dict(state=self.state,message=self.message)

    def _transition(self,state,message):
        with self.lock:
            self.state,self.message=state,message
        self.log(state,message)

    def _once(self,key,kind,message):
        with self.lock:
            if key in self.seen:
                return
            self.seen.add(key)
        self.log(kind,message)

    def start(self,station):
        self.station=station
        self.log('session','2호기 관제 시작 · 빈 차 이동 후 정차 확인 및 다음 명령 대기')
        self._connect()
        self.observer=threading.Thread(target=self._observe,daemon=True,name='field02-status')
        self.observer.start()

    def _connect(self):
        self.receiver_error=None
        self.tls_error=False
        self.trial=uuid.uuid4().hex
        self._transition('connecting','Jetson 로그인 중 · AGV 창을 확인하세요.')
        self.worker=threading.Thread(target=self._receiver,daemon=True,name='field02-ssh')
        self.worker.start()

    def reconnect(self):
        with self.lock:
            require(not self.closed.is_set() and self.state=='error' and not self.approved
                    and not self.armed and not self.accepted and not self.result
                    and (not self.worker or not self.worker.is_alive()),'기존 접속 상태 확인 필요')
            self._connect()

    def awaiting_next(self,session):
        with self.lock:
            return (self.session==session and self.approved and self.armed and self.accepted
                    and self.result and self.state=='stopped' and not self.closed.is_set()
                    and self.idle_trial==self.trial and self.child is not None
                    and self.child.poll() is None)

    def next_mission(self,previous,new):
        """Acknowledge completed cleanup and request standby only, never a release."""
        with self.lock:
            require(self.awaiting_next(previous) and self.station.m.session==new
                    and self.station.order_folder==self.folder/new and new!=previous
                    and self.folder==active_folder(self.root), '정차 후 세션 변경 확인 필요')
            old=self.trial
            trial=uuid.uuid4().hex
            evidence=self.root/('check-'+trial)
            evidence.mkdir()
            self.session=self.journal.session=new
            self.order_folder=self.station.order_folder
            self.trial,self.evidence=trial,evidence
            self.idle_trial=self.receiver_error=None
            self.tls_error=False
            self.approved=self.armed=self.accepted=self.result=False
            self.seen.clear()
            self.planned_route=()
            self.origin=self.entry=self.destination=None
            self.mapped=False
            self._transition('connecting','이전 명령 종료 · 새 이동·정지 채널 확인 중')
            self.child.stdin.write(('NEXT '+old+' '+new+' '+trial+'\n').encode('ascii'))
            self.child.stdin.flush()

    def prepare(self,origin='N06',entry='E6',destination='N03'):
        with self.lock:
            require(self.state=='standby' and not self.approved and not self.closed.is_set()
                    and self.child is not None and self.child.poll() is None and not self.pending,
                    'Jetson 준비 상태를 먼저 확인하세요.')
            from server.charge_trip import plan_trip
            route=plan_trip(self.session,origin,entry,[destination])[1]['nodes']
            require(tuple(route)==self.planned_route and origin!=destination,'경로가 변경되었습니다.')
            self.origin,self.entry,self.destination=origin,entry,destination
            self.mapped=(origin,entry,destination)!=('N06','E6','N03')
            verify='VERIFY '+self.trial
            if self.mapped:
                verify+=' '+json.dumps([origin,entry,route],separators=(',',':'))
            self.approved=True
            self._transition('verifying','정차 영상과 본선 방향을 확인합니다.')
            self.child.stdin.write((verify+'\n').encode('ascii'))
            self.child.stdin.flush()

    def _receiver(self):
        error='Jetson 연결 종료 · 정차 여부를 확인하세요.'
        try:
            require(self.folder==active_folder(self.root),'관제 세션 변경')
            args=command(self.ticket,self.trial,west=True,paired=True,web=True)
            self.pending=renew_pair.receipt(self.root).get('pending') is True
            env=self.auth
            if env is not None:
                from server.tools.session_ssh import batch
                args=batch(args,env)
            else:
                env={k:v for k,v in os.environ.items() if not k.startswith(('AGV_', 'MQTT_'))}
            self.evidence=self.root/('check-'+self.trial)
            self.evidence.mkdir()
            print('Jetson 2번 로그인 · 비밀번호 요청이 나오면 이 창에만 입력하세요.',flush=True)
            with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env) as proc:
                with self.lock:
                    self.child=proc
                try:
                    for raw in proc.stdout:
                        if len(raw)>524288:
                            raise ValueError('invalid receiver output')
                        line=raw.decode('utf8',errors='replace').strip()
                        self._line(line)
                        if self.closed.is_set():
                            break
                finally:
                    if proc.poll() is None and (self.closed.is_set() or sys.exc_info()[0]):
                        proc.terminate()
                code=proc.wait()
                (self.evidence/'exit.txt').write_text(str(code),encoding='ascii')
                if code==255:
                    error='SSH 접속 종료 · 전원과 Wi-Fi를 확인하세요.'
                elif code and self.approved:
                    error='출발 상태 또는 통신 확인 실패 · 현장에서 정차를 확인하세요.'
        except Exception as exc:
            error='수신기 확인 실패 · '+type(exc).__name__
        finally:
            with self.lock:
                self.child=None
            if not self.result:
                self._transition('error',self.receiver_error or error)

    def _line(self,line):
        if line.startswith('FIELD_CLOCK ') and len(line)==22 and line.isascii() and line[12:].isdigit():
            stamp=datetime.fromtimestamp(int(line[12:]),timezone.utc).replace(tzinfo=None)
            self.log('clock','Jetson UTC '+stamp.isoformat())
        elif line.startswith('FIELD_TUNNEL '):
            self.tls_error='CERTIFICATE_VERIFY_FAILED' in line
            self.log('tunnel','SSH 터널 진단 · '+''.join(x for x in line[13:93] if x.isalnum() or x in ' _-'))
        elif line.startswith('FIELD_ARM '+self.trial+' '):
            require(self.state=='connecting' and not self.approved,'unexpected arm report')
            matched,ticks=json.loads(line.split(' ',2)[2])
            require(type(matched) is bool and type(ticks) is list and len(ticks) in (0,5)
                    and all(type(x) is int and 0<=x<=1023 for x in ticks),'invalid axes')
            report='정지 5축 실측(틱) '+str(ticks) if ticks else '팔 5축 읽기 실패'
            report+=' · 제자리 집기 코드 2종 '+('일치' if matched else '미확인')
            self.log('arm_check',report)
            print('Jetson SSH 연결 · '+report+' · 구동 없음',flush=True)
        elif line=='FIELD_SUBSCRIBED '+self.trial:
            require(self.state=='connecting' and not self.approved,'unexpected subscription')
            if self.pending:
                rec=renew_pair.receipt(self.root)
                require(rec.pop('pending',False) is True,'unexpected subscription')
                rec.update(ack=[1,1])
                with (self.root/renew_pair.VERIFIED).open('x',encoding='utf8') as fp:
                    json.dump(rec,fp)
                self.pending=False
            self.log('mqtt','SSH 터널과 인증서로 이동·정지 채널 구독 시험 통과')
        elif line=='FIELD_VIEW_BLOCKED '+self.trial:
            require(self.state=='connecting' and not self.approved,'unexpected pose check')
            note='Jetson SSH·MQTT 연결 완료 · 주행 자세와 카메라 보정값이 달라 출발 차단 · 5초마다 정지 자세 재확인'
            self._transition('view_blocked',note)
            print(note,flush=True)
        elif line=='FIELD_STEERING 2045c939 '+self.trial:
            require(self.state in ('connecting','view_blocked') and not self.approved,'unexpected steering')
            self.log('controller','Jetson 2번 · 팀 본선 추적 2045c939 로드 완료 · 지도 주행 대기')
        elif line=='FIELD_STANDBY '+self.trial:
            require(not self.pending and self.state in ('connecting','view_blocked') and not self.approved,'unexpected standby')
            self._transition('standby','Jetson 로그인 완료 · 경로 미리보기 후 출발 위치 확인을 요청하세요.')
            # SSH stdout is consumed here. Only echo this validated local notice.
            try:
                print('Jetson 2번 로그인 완료 · 이 창을 유지하세요.\n'
                      '자동으로 열린 8790 관제 탭에서 출발 패치, 진입 방향, 목적지를 선택하세요.\n'
                      '경로 미리보기 → 출발 위치 확인 요청 후 차량 보고가 시작됩니다. 아직 주행 명령은 전송되지 않았습니다.',
                      flush=True)
            except (OSError, ValueError):
                pass  # A closed console must not interrupt the SSH reader.
        elif line==('FIELD_READY '+self.trial if self.mapped else 'TEAM_READY N06 stationary. Waiting for a single N03 order.'):
            require(self.approved and not self.armed and self.state=='verifying','unexpected ready')
            self.evidence=probe.STATE/'trials'/self.trial
            self.evidence.mkdir(parents=True)
            with (self.order_folder/'armed.json').open('x') as fp:
                json.dump(dict(trial=self.trial,origin=self.origin,entry=self.entry,route=self.planned_route,received=time.time()),fp)
            self.armed=True
            self._transition('ready','기체에서 '+self.origin+(' 가지선' if self.origin=='D08' else ' 본선')+'과 이동·정지 구독 확인')
        elif line=='FIELD_ACCEPTED '+self.trial:
            require(self.armed and not self.accepted,'unexpected acceptance')
            self.accepted=True
            self._transition('running','Jetson이 '+self.destination+' 이동 명령을 수락했습니다.')
        elif line.startswith('TEAM_RESULT '):
            item=json.loads(line.split(' ',1)[1])
            require(self.accepted and not self.result and item['trial_id']==self.trial
                    and item['order_id']==self.session+'-transit' and item['action']==('server_map' if self.mapped else 'server_west')
                    and (not self.mapped or item.get('nodes')==list(self.planned_route))
                    and item['stop_commanded'] is True,'invalid response')
            save_result(self.evidence,item,self.destination)
            self.result=True
            if item['motion_detected']:
                self.log('motion','바닥 카메라에서 이동 감지')
            reference=item.get('reference_stop') is True
            note=self.destination+' 정차 기준 감지' if reference else '도착 미확인'
            self._transition('stopped',note+' · 제동 명령 전송 · 실제 위치는 현장에서 확인하세요.')
            if not reference:
                self.log('reason','중단 사유 · '+str(item.get('detail') or item['reason'])[:120])
            try:
                record(read_evidence(self.evidence/'evidence.json'))
            except (OSError,ValueError,RuntimeError,sqlite3.Error):
                self.log('journal','별도 실물 작업 DB 반영 보류 · 주행 기록은 저장됨')
        elif line=='FIELD_IDLE '+self.trial:
            with self.lock:
                require(self.result and self.accepted and self.state=='stopped'
                        and self.idle_trial is None,'unexpected end of order')
                self.idle_trial=self.trial
                self._transition('stopped','제동 명령 전송 완료 · 차체 정지와 실제 위치를 확인한 뒤 다음 명령을 준비하세요.')
        elif line.startswith('AGV_STOP_PHOTO '):
            save_photo(self.evidence,line)
        elif line.startswith(('ValueError:', 'RuntimeError:', 'ModuleNotFoundError:', 'TimeoutError:')):
            # Do not copy arbitrary terminal contents into the browser.
            text='기체 검사 실패'
            if 'D08 alignment' in line:
                text='D08 출발 차단 · 하늘색 N08과 검은 T자 선의 위치를 확인하세요.'
            elif 'align vehicle over through line' in line:
                text='본선 정렬 확인 필요 · 차량 앞쪽 검은 선과 두 궤도의 중심을 확인하세요.'
            elif 'floor exposure' in line:
                text='바닥 밝기 확인 필요 · 카메라 가림이나 조명을 확인하세요.'
            elif 'camera frozen or vehicle moved' in line:
                text='정차 영상 확인 실패 · 카메라 정지 또는 차체 움직임을 확인하세요.'
            elif 'west' in line or 'N06' in line:
                text='출발 패치·방향·본선 또는 카메라 영상 확인 필요'
            elif 'receiver probe' in line and getattr(self,'tls_error',False):
                text='인증서 검증 실패 · Jetson 시각과 인증서 유효 기간을 확인하세요.'
            elif 'receiver probe' in line:
                text='출발 전 MQTT 구독 시험 실패 · SSH 터널과 브로커를 확인하세요.'
            elif 'relay' in line:
                text='기체의 MQTT 연결 실패 · SSH 터널과 브로커를 확인하세요.'
            elif 'camera tilt outside team setting' in line:
                text='5번 카메라가 팀의 25° 설정 범위를 벗어났습니다. 주행 전에 각도를 확인하세요.'
            elif 'profile or camera pose changed' in line:
                text='주행 설정 또는 1·5번 카메라 각도가 보정값과 다릅니다.'
            elif 'expired' in line or 'no order' in line:
                text='확인 대기 시간 만료'
            self.receiver_error=text
            self.log('error',text)

    def delivered(self,message):
        if message.get('type')!='robot.state':
            return
        row=message.get('data') or {}
        if row.get('agv_id')!='AGV_02' or row.get('position_valid') is not True:
            return
        node,status=row.get('current_node'),row.get('status')
        if node in self.planned_route and status in ('idle','moving','waiting'):
            self._once(('ue',node,status),'unreal','Unreal에 위치 전송 · '+node+' · '+status)

    def inspect_report(self,snap):
        row,last=snap['robot'],snap.get('last') or {}
        if snap.get('phase')=='HOLDING':
            self._once('holding','stop','정지 요청 전달 중 · 실제 정차 미확인')
            return
        if row.get('link')!='ONLINE' or row.get('age') is None or row['age']>=.5:
            return
        if last.get('order_id')!=self.session+'-transit':
            return
        node=row.get('node')
        if last.get('status')=='MOVING' and node in self.planned_route:
            self._once(('road',node),'progress','주행 상태 수신 · '+node)
        proof=snap.get('route_check') or {}
        if (snap.get('phase')=='PARKED' and node==self.destination and proof.get('verdict')=='verified'
                and proof.get('patch')==self.destination and not last.get('error')):
            self._once('parked','parked','관제에서 '+self.destination+' 경로와 정차 보고 확인 · 실물 중심은 현장 확인 필요')

    def _observe(self):
        while not self.closed.wait(.1):
            self.inspect_report(self.station.status_snapshot())
            self._flush_twin()

    def close(self):
        self.closed.set()
        with self.lock:
            proc=self.child
        if proc is not None and proc.poll() is None:
            proc.terminate()
        for thread in (self.worker,self.observer):
            if thread and thread.is_alive():
                thread.join(timeout=2)
        if not self.observer or not self.observer.is_alive():
            self._flush_twin()
