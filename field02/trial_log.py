"""Project verified physical-2 observations into the existing 03 operation log.

    python -B -m field02.trial_log evidence.json
    python -B -m field02.trial_log evidence.json --record

The caller verifies actual movement and the two independent endpoint checks.
This importer never interprets a motor command, odometer or planned route as
proof. MOVE uses the observation time. Subsequent entries use PC record time,
so elapsed measures time to recording, not the travel duration.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'physical_observation'
ORIGINS = {'floor_camera': '바닥 카메라', 'operator': '현장 확인'}
FLAGS = ('motion_detected', 'stop_commanded', 'stopped_confirmed', 'reached_confirmed')
FIELDS = {'robot', 'trial_id', 'target', 'motion_source', 'motion_confirmed_at', 'reason', *FLAGS}


def unique_fields(items):
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError('중복된 증거 항목')
        result[name] = value
    return result


def read_evidence(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 16384:
        raise ValueError('작은 로컬 JSON 증거 파일이 필요합니다.')
    return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)


def observations(data, now):
    if (not isinstance(data, dict) or set(data) != FIELDS or data['robot'] != 'physical-2'
            or data['target'] not in {'N%02d' % i for i in range(1,9)} or not isinstance(data['trial_id'], str)
            or not re.fullmatch('[0-9a-f]{32}', data['trial_id'])
            or not isinstance(data['motion_source'], str) or data['motion_source'] not in ORIGINS
            or any(type(data[key]) is not bool for key in FLAGS)):
        raise ValueError('2번 기체, 시험 ID, 목표와 확인 항목을 검토하세요.')
    reason = data['reason']
    if not isinstance(reason, str) or not reason.isprintable() or len(reason) > 240:
        raise ValueError('사유는 최대 240자의 한 줄이어야 합니다.')
    detected, commanded, stopped, reached = (data[key] for key in FLAGS)
    stamp = data['motion_confirmed_at']
    if detected or stamp is not None:
        if type(stamp) not in (int, float) or not 0 < stamp <= now or not math.isfinite(stamp):
            raise ValueError('PC에서 확인한 실제 이동 시각이 필요합니다.')
    trial, target = data['trial_id'], data['target']
    rows = []

    def add(key, kind, at, message):
        rows.append(dict(event_id=f'trial02:{trial}:{key}', run_id=trial, agv_id='AGV_02',
                         timestamp=datetime.fromtimestamp(at, timezone.utc).isoformat(),
                         event_type=kind, current_node=target if kind == 'ARRIVAL' else None,
                         target_node=target, product_type=None, shelf_id=None, source=SOURCE,
                         message=message, elapsed=round(at - stamp, 3) if detected else 0.))

    if detected:
        add('move', 'MOVE', stamp, f'{target} 방향 실물 이동 확인 · ' + ORIGINS[data['motion_source']])
    if detected and reached and stopped:
        add('arrival', 'ARRIVAL', now, f'{target} 실물 도착 및 정차 확인')
    else:
        # A later observation may confirm a stop after an initial command.
        # Keep both observations, without treating retries as new evidence.
        phase = ''.join(str(int(data[key])) for key in FLAGS)
        details = [f'목표 {target}']
        if not detected:
            details.append('실제 이동 미확인')
        details.append('정지 명령 전송' if commanded else '정지 명령 전송 미확인')
        details.append('실물 정차 확인' if stopped else '실물 정차 미확인')
        details.append('도착 판정 보류' if reached else '도착 미확인')
        if reason.strip():
            details.append(reason.strip())
        add('status-' + phase, 'ACTION', now, ' · '.join(details))
    return rows


def physical_journal():
    # Only the passive tower profile has this database. No caller-supplied DB,
    # automatic schema creation or fallback to the training / transit journals.
    config = ROOT / 'server/examples/live_two_towers.json'
    spec = json.loads(config.read_bytes(), object_pairs_hook=unique_fields)
    expected = ROOT / 'data/live-two-towers-routes.sqlite3'
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    if (os.getenv('AGV_SIM_CONFIG') or os.getenv('AGV_LIVE_DEMO') == '1'
            or settings.get('AGV_JETSON_02') != 'physical-2' or settings.get('AGV_JETSON_01') == 'physical-2'
            or spec.get('dispatch_enabled') is not False or spec.get('auto_observe') is not False
            or spec.get('robots') != {} or (config.parent / spec['map_file']).resolve() != ROOT / 'maps/mat_ssafy_v3.json'
            or (config.parent / spec['route_database']).resolve() != expected
            or not expected.is_file() or expected.is_symlink()):
        raise ValueError('03번 실물 관측 환경과 전용 기록 DB가 필요합니다.')
    return expected


def record(data):
    """Atomically append new phases only. No order, telemetry or inventory writes."""
    rows = observations(data, time.time())
    path = physical_journal()
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=1)) as db, db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN IMMEDIATE')
        meta = dict(db.execute("SELECT key,value FROM allocation_meta WHERE key IN ('live_route_mode','active_map')"))
        if (meta.get('live_route_mode') != 'v1' or meta.get('active_map', 'mat_ssafy_v3@v0') != 'mat_ssafy_v3@v0'
                or db.execute("SELECT type FROM sqlite_master WHERE name='operation_logs'").fetchone() != ('table',)
                or db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='operation_logs'").fetchone()):
            raise ValueError('실물 작업 로그 저장소를 확인하세요.')
        previous = {}
        trial = data['trial_id']
        for key, robot, target, source, stamp, message in db.execute(
                'SELECT event_id,agv_id,target_node,source,timestamp,message FROM operation_logs WHERE run_id=?',
                (trial,)):
            if ((robot, target, source) != ('AGV_02', data['target'], SOURCE)
                    or not key.startswith(f'trial02:{trial}:')):
                raise ValueError('다른 작업이나 목표에 사용한 시험 ID입니다.')
            previous[key] = (stamp, message)
        move = previous.get(f'trial02:{trial}:move')
        if move and (rows[0]['event_type'] != 'MOVE' or move != (rows[0]['timestamp'], rows[0]['message'])):
            raise ValueError('같은 시험의 이동 시각 또는 확인 근거가 바뀌었습니다.')
        if f'trial02:{trial}:arrival' in previous:
            return []
        new = [row for row in rows if row['event_id'] not in previous]
        db.executemany('''INSERT INTO operation_logs (
            event_id,timestamp,run_id,agv_id,event_type,current_node,target_node,
            product_type,shelf_id,source,message,elapsed) VALUES (
            :event_id,:timestamp,:run_id,:agv_id,:event_type,:current_node,:target_node,
            :product_type,:shelf_id,:source,:message,:elapsed)''', new)
        return new


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('evidence', type=Path)
    parser.add_argument('--record', action='store_true', help='검증한 실물 관측만 기존 03번 작업 로그에 추가')
    args = parser.parse_args(argv)
    try:
        evidence = read_evidence(args.evidence)
        rows = record(evidence) if args.record else observations(evidence, time.time())
    except (ValueError, KeyError, OSError, TypeError, OverflowError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps(dict(mode='record' if args.record else 'dry-run', run_id=evidence['trial_id'],
                          count=len(rows), logs=rows), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
