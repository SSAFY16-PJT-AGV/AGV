"""PC-only history for physical-2. No connection, deployment or motor control.

    python -B -m field02.turn_memory --dry-run
    python -B -m field02.turn_memory

The CLI only publishes the local history. Saving a verified profile is a
separate, explicit call to record_profile for one future uninterrupted trial.
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time

from agv import robotcfg
from .probe import ROOT, STATE
from .trial_log import observations, read_evidence


ROBOT = 'physical-2'
HISTORY = {
    '87a11f34d5b45fa5b8aa34d38e666b88': ('25B', '시간 제한으로 종료. 전체 시험 시간만 확인됨'),
    '53a5050a141b5052889546d2b48ab836': ('25C', '전원 꺼짐으로 결과와 구동 시간 미수신'),
    '77946c633bf45b55a0807008d0b205f4': ('25D', '분할 회전 중 목표 방향을 넘긴 뒤 시간 제한으로 종료'),
    '262a8fcfb372542bbc16d846063c5afa': ('25E', '오른쪽 보정으로 정렬한 분할 회전의 마지막 구간'),
    '7b8d5d5df57344b0aeffc37b8ba7dd7c': ('33', 'N06 관제 명령의 첫 좌회전. 약 90도에서 제한 시간에 도달'),
    'f3c4a266f43b470fbd7c402a367d8e71': ('34', 'N06 분할 좌회전 후 본선과 차체 중심이 어긋나 수동 재정렬'),
}
COMMANDS = {'left': [-.22, .22], 'right': [.22, -.22]}
STRIPE_STOPS = ('E10 pivot stopped at stripe; verify heading',
                'E10 stripe at center; verify heading')


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _folder(trial_id):
    _require(isinstance(trial_id, str) and re.fullmatch('[0-9a-f]{32}', trial_id), '시험 ID 오류')
    folder = STATE/'trials'/trial_id
    _require(folder.is_dir() and not folder.is_symlink() and folder.resolve() == folder.absolute(),
             '2번 기체의 로컬 시험 폴더가 필요합니다.')
    return folder


def _read(folder, name):
    path = folder/name
    data = read_evidence(path) if path.exists() else {}
    _require(isinstance(data, dict), '시험 파일 형식 오류')
    return data


def _exit_code(folder):
    path = folder/'exit.txt'
    if path.is_file() and not path.is_symlink() and path.stat().st_size <= 16:
        return int(path.read_text(encoding='ascii').strip())
    return None


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _timing(result):
    """command_span_s is measured from first send to braking, not process start."""
    duration = result.get('command_span_s')
    elapsed, last = result.get('elapsed_s'), result.get('last_command_s')
    count, frames = result.get('command_count'), result.get('frames')
    _require(type(count) is int and count > 0 and type(frames) is int and frames == count+1
             and all(_number(v) for v in (duration, elapsed, last))
             and .3 < duration <= 8. and duration <= count*.15
             and 0 < last <= 8. and -.001 <= elapsed-duration <= .16
             and -.001 <= elapsed-last <= .16 and abs(duration-last) <= .151,
             '연속 명령 시간과 프레임 수 불일치')
    # The supervisor samples the control stripe every fourth frame.
    trace = result.get('turn_trace')
    _require(isinstance(trace, list) and len(trace) == (frames+3)//4, '영상 시각 기록 누락')
    prev, gap, returning = None, False, False
    for row in trace:
        _require(isinstance(row, list) and len(row) == 3, '영상 기록 형식 오류')
        t, xs, blue = row
        _require(_number(t) and 0 <= t <= elapsed+.006 and isinstance(xs, list)
                 and all(_number(x) and 0 <= x < 320 for x in xs)
                 and _number(blue) and 0 <= blue <= 1
                 and (t <= .16 if prev is None else 0 < t-prev <= .61), '영상 시각 불연속')
        if prev is None:
            _require(len(xs) == 1 and abs(xs[0]-160.) <= 43, '회전 시작 본선 미확인')
        if gap and len(xs) == 1:
            returning |= xs[0] < 136 if result['turn_side'] == 'left' else xs[0] > 184
        gap |= t > .3 and not xs and blue < .04
        prev = t
    _require(gap and returning and elapsed-prev <= .62, '회전 중 선 이탈 및 복귀 방향 미확인')
    return float(duration)


def _centered_stripe(folder, cfg):
    """Independently check the last buffered frame, never a live camera."""
    import cv2
    import numpy as np
    from agv.linecam import analyze

    photo = folder/'last.jpg'
    _require(photo.is_file() and not photo.is_symlink() and 0 < photo.stat().st_size <= 524288,
             '마지막 바닥 영상 누락')
    raw = photo.read_bytes()
    _require(raw.startswith(b'\xff\xd8\xff') and raw.endswith(b'\xff\xd9'), 'JPEG 영상 오류')
    frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
    _require(frame is not None and frame.shape == (240,320,3) and frame.dtype == np.uint8,
             '바닥 영상 크기 오류')
    a = analyze(frame, dict(cfg, line=dict(cfg['line'], v_split=.42)))
    i = a.ctrl_idx
    rows = a.rows[i-2:i+3]
    _require(len(rows) == 5 and all(len(row) == 1 and abs(row[0]-160.) < 24 for _, row in rows)
             and all(8 <= a.widths[j][0] <= 42 for j in range(i-2, i+3))
             and all(abs(p[1][0]-q[1][0]) <= 12 for p, q in zip(rows, rows[1:])),
             '마지막 바닥 영상에서 중앙 본선 미확인')


def _candidate(folder, result, confirmed, code):
    """Validate a single full trial. Never concatenate separate attempts."""
    if folder.name in HISTORY:
        raise ValueError(HISTORY[folder.name][1])
    side = result.get('turn_side')
    _require(code == 0 and side in COMMANDS and result.get('action') == 'turn_'+side
             and result.get('reason') in STRIPE_STOPS and result.get('pivot_command') == COMMANDS[side]
             and result.get('remainder') is False and result.get('final_alignment') is False
             and result.get('boosted', False) is False and result.get('interrupted', False) is False
             and all(result.get(k) is True for k in
                     ('empty_seen','stop_commanded','motion_detected','turn_motion')),
             '완전한 단일 유턴과 영상 정차 기록 필요')
    evidence = _read(folder, 'evidence.json')
    for data in (evidence, confirmed):
        observations(data, time.time())
        _require(data['trial_id'] == folder.name and data['target'] == 'N06'
                 and data['motion_detected'] and data['stop_commanded'] and not data['reached_confirmed'],
                 '기체·시험·정차 기록 불일치')
    _require(evidence['motion_source'] == 'floor_camera' and evidence['reason'] == result['reason']
             and confirmed['stopped_confirmed'], '카메라 이동과 현장 정지 확인 필요')
    duration = _timing(result)
    cfg = robotcfg.resolve(robot=ROBOT).cfg
    _centered_stripe(folder, cfg)
    from agv.runner import RECOVER_DEFAULT
    from agv.turn_profile import verified_profile
    profile = dict(robot=ROBOT, side=side, verified=True, command=.22,
                   duration_s=duration, trial_id=folder.name)
    return verified_profile(dict(cfg, turn_profiles={side: profile}), side,
                            dict(RECOVER_DEFAULT, **cfg.get('recover', {})))


def record_profile(trial_id, *, operator_confirmed=False):
    """True explicitly attests one uninterrupted 180° turn and correct stopped heading.

    No CLI flag calls this function. The PC-local robot config is the sole
    destination. Recheck original files rather than trusting the summary.
    """
    _require(operator_confirmed is True, '현장에서 단일 180도 유턴 및 정지 방향 확인 필요')
    folder = _folder(trial_id)
    profile = _candidate(folder, _read(folder, 'result.json'), _read(folder, 'confirmed.json'),
                         _exit_code(folder))
    path = Path(robotcfg.robot_config_path(ROBOT))
    _require(path.is_file() and not path.is_symlink()
             and path.resolve() == ROOT/'agv'/'config'/'robots'/ROBOT/'explore.json'
             and not Path(str(path)+'.tmp').is_symlink(), '로컬 2번 기체 설정 확인 필요')
    current = robotcfg.read_json(str(path))
    _require(current.get('robot', {}).get('id') == ROBOT
             and isinstance(current.get('turn_profiles', {}), dict), '2번 설정 불일치')
    if current.get('turn_profiles', {}).get(profile['side']) != profile:
        def write(config):
            _require(config == current, '저장 전 설정 변경 감지')
            config.setdefault('turn_profiles', {})[profile['side']] = profile
        robotcfg.update(str(path), write, robot=ROBOT)
    return profile


def _summary(folder, result):
    label = HISTORY.get(folder.name, (None,))[0]
    confirmed = _read(folder, 'confirmed.json')
    if confirmed:
        observations(confirmed, time.time())
        _require(confirmed['trial_id'] == folder.name, '현장 확인 시험 ID 불일치')
    note = confirmed.get('reason', '')
    match = re.search(r'약 (\d+)(?:~(\d+))?도', note)
    operator = dict(note=note, stopped=confirmed.get('stopped_confirmed'))
    if match:
        operator['angle_kind'] = ('overshoot' if '초과' in note else
                                  'additional' if '추가' in note else 'approximate')
        operator['angle_deg'] = [int(match[1]), int(match[2])] if match[2] else int(match[1])
    code = _exit_code(folder)
    try:
        _candidate(folder, result, confirmed, code)
        reject = None
    except ValueError as exc:
        reject = str(exc)
    return dict(label=label, trial_id=folder.name, exit_code=code, reason=result.get('reason'),
                action=result.get('action'), side=result.get('turn_side', 'left' if label in ('25B','25C') else None),
                elapsed_s=result.get('elapsed_s'), command_span_s=result.get('command_span_s'),
                command_count=result.get('command_count'), pivot_command=result.get('pivot_command'),
                source_only_command=COMMANDS['left'] if label == '25B' else None,
                operator=operator, candidate=reject is None, excluded_reason=reject)


def history():
    trials = []
    for path in sorted((STATE/'trials').iterdir(), key=lambda p:p.stat().st_ctime_ns):
        if not re.fullmatch('[0-9a-f]{32}', path.name) or not path.is_dir():
            continue
        folder = _folder(path.name)
        result = _read(folder, 'result.json')
        if folder.name in HISTORY or result.get('action') in ('turn_left','turn_right','trim_left','trim_right'):
            trials.append(_summary(folder, result))
    return dict(robot=ROBOT, trials=trials,
                candidates=[row['trial_id'] for row in trials if row['candidate']])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--dry-run', action='store_true', help='저장하지 않고 결과만 출력')
    args = parser.parse_args(argv)
    text = json.dumps(history(), indent=2, ensure_ascii=False, allow_nan=False)
    if not args.dry_run:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf8', dir=STATE, delete=False) as tmp:
            tmp.write(text+'\n')
        try:
            os.replace(tmp.name, STATE/'turn-history.json')
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
    print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
