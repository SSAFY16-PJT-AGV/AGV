"""Read AGV_02 logs and optional record_demo live.jsonl without opening any connections.

    python -B -m field02.link_audit --seconds 60
    python -B -m field02.link_audit --samples PATH/live.jsonl --split 2026-12-23T11:38:00
    python -B -m field02.link_audit --probe PATH/link-123.json
    python -B -m field02.link_audit --start 2026-12-23T02:40:00Z --end 2026-12-23T02:41:00Z

ISO times without an offset are Korean local times. UE log lines are UTC.
Windows are [start, end). Intervals and sample ages are not TCP round trips.
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import time

from server.map_tracking import MAP_ID, TTL
from server.ultrasonic_risk import risk_message


ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / 'AGV-Twin/Saved/Logs/agvSimulation.log'
ESP = ROOT / '.venv/esp32-02.json'
KST = timezone(timedelta(hours=9))
UE_TIME = re.compile(rb'^\[(\d{4}\.\d\d\.\d\d-\d\d\.\d\d\.\d\d:\d{3})\]')
MESSAGE = b'[WebSocket] Received: '
UPDATE = b'[RiskMap] Updated: AGV_02 '


def epoch(value):
    try:
        number = float(value)
    except ValueError:
        stamp = datetime.fromisoformat(value)
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=KST)).timestamp()
    if not math.isfinite(number):
        raise ValueError('invalid time')
    return number


def local(stamp):
    return datetime.fromtimestamp(stamp, KST).isoformat(timespec='milliseconds')


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def lines(path):
    """Snapshot a bounded prefix, releasing each handle before parsing or yielding."""
    size = path.stat().st_size
    offset, partial = 0, b''
    while offset < size:
        with path.open('rb') as stream:
            stream.seek(offset)
            chunk = stream.read(min(size - offset, 1024 * 1024))
        if not chunk:
            raise ValueError('log rotated during snapshot')
        offset += len(chunk)
        *complete, partial = (partial + chunk).split(b'\n')
        yield from complete
    if partial:
        yield partial


def ue_events(path):
    for line in lines(path):
        if b'AGV_02' not in line or (MESSAGE not in line and UPDATE not in line):
            continue
        match = UE_TIME.match(line)
        if not match:
            continue
        try:
            dt = datetime.strptime(match[1].decode(), '%Y.%m.%d-%H.%M.%S:%f')
            stamp = dt.replace(tzinfo=timezone.utc).timestamp()
            if UPDATE in line:
                yield stamp, 'map', None
                continue
            packet = json.loads(line.partition(MESSAGE)[2])
            data = packet['data']
            if data['agv_id'] != 'AGV_02':
                continue
            xy = number(data.get('x')) and number(data.get('y'))
            if packet['type'] == 'robot.state' and data.get('mode') == 'external':
                if data.get('position_valid') is False and data['status'] == 'stale':
                    yield stamp, 'stale', None
                elif xy and data.get('position_valid') is True and data['status'] != 'stale':
                    yield stamp, 'position', data.get('current_node')
                else:
                    yield stamp, 'invalid_position', None
            elif packet['type'] == 'robot.risk' and data.get('source') == 'ultrasonic':
                cm = data.get('distance_cm')
                if (xy and number(cm) and 2 <= cm < 199
                        and data.get('risk') == risk_message('AGV_02', cm, data)['data']['risk']):
                    yield stamp, 'risk', cm
                else:
                    yield stamp, 'invalid_risk', None
        except (ValueError, KeyError, TypeError, AttributeError):
            continue


def samples(path):
    for line in lines(path):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # An in-progress JSONL append can end in a partial row.
        if isinstance(row, dict) and number(row.get('time')):
            yield row


def probe_times(path):
    """Jetson wall time can be days off. Use only PC completion time and measured SSH RTT."""
    probe = json.loads(path.read_bytes())
    if not isinstance(probe, dict) or not isinstance(probe.get('measurements'), list):
        raise ValueError('expected link_probe JSON')
    pairs = sorted((row['pc_epoch'], row['delay_ms']) for row in probe['measurements']
                   if isinstance(row, dict) and number(row.get('pc_epoch')) and
                   number(row.get('delay_ms')) and row['delay_ms'] >= 0)
    if not pairs:
        raise ValueError('no completed SSH measurements')
    return pairs


def distribution(values):
    values = sorted(values)
    if not values:
        return None
    return {key: round(values[math.ceil(fraction * len(values)) - 1], 1)
            for key, fraction in [('p50', .50), ('p95', .95), ('max', 1.)]}


def cadence(stamps, start, end):
    stamps = sorted(stamps)
    gaps = [round((b - a) * 1000, 3) for a, b in zip(stamps, stamps[1:])]
    return dict(count=len(stamps), gap_ms=distribution(gaps), gaps_ge_1s=sum(g >= 1000 for g in gaps),
                leading_ms=round((stamps[0] - start) * 1000, 1) if stamps else None,
                trailing_ms=round((end - stamps[-1]) * 1000, 1) if stamps else None)


def sensor_state(esp):
    if esp.get('status') != 'fresh':
        return str(esp.get('status') or 'unknown')
    if esp.get('published') is not True:
        return 'unpublished'
    try:
        cm = float(esp['value'])
    except (KeyError, TypeError, ValueError):
        return 'unknown'
    return 'valid' if 2 <= cm < 199 else 'out_of_range'


def server_pose(row):
    vision = row.get('vision') or row
    tracking = vision.get('tracking') or {}
    if row.get('ready') is not True:
        return 'not_ready', None
    if tracking.get('state') != 'live':
        return tracking.get('state') or 'missing', None
    for pose in tracking.get('robots', []):
        if (pose.get('robot_id'), pose.get('agv_id')) != ('physical-2', 'AGV_02'):
            continue
        stamp = pose.get('captured_at')
        if (tracking.get('map_id') != MAP_ID or pose.get('source') not in ('patch', 'node', 'pose')
                or not number(stamp) or not number(pose.get('x')) or not number(pose.get('y'))):
            return 'invalid', None
        if not -.25 <= row['time'] - stamp < TTL:
            return 'expired_at_poll', None
        return 'valid', pose
    return 'no_02', None


def compare(rows, events, start, end):
    """Match observation state at poll time, never infer transport latency or packet identity."""
    counts, agreement, esp = Counter(), Counter(), {}
    ages, polls, captures = [], [], set()
    cursor, last = 0, None
    for row in rows:
        now = row['time']
        if not start <= now < end:
            continue
        polls.append(now)
        while cursor < len(events) and events[cursor][0] <= now:
            if events[cursor][1] in ('position', 'stale', 'invalid_position'):
                last = events[cursor]
            cursor += 1
        sensor = row.get('esp') or {}
        stamp = sensor.get('timestamp')
        if number(stamp) and start <= stamp <= now:
            esp[stamp] = sensor_state(sensor)
        state, pose = server_pose(row)
        counts[state] += 1
        if pose:
            captures.add(pose['captured_at'])
            ages.append((now - pose['captured_at']) * 1000)
        if not last or now - last[0] >= TTL:
            agreement['no_recent_ue'] += 1
        elif last[1] == 'position' and pose:
            agreement['same_node' if last[2] == pose.get('current_node') else 'different_node'] += 1
        elif last[1] == 'position':
            agreement['ue_only'] += 1
        else:
            agreement['server_only' if pose else 'neither'] += 1
    return dict(polls=cadence(polls, start, end), positions=counts, unique_captures=len(captures),
                pose_age_at_poll_ms=distribution(ages), pose_age_ge_1s=sum(age >= 1000 for age in ages),
                latest_ue_at_poll=agreement, esp_unique=Counter(esp.values()),
                esp_valid_reports=cadence([t for t, state in esp.items() if state == 'valid'], start, end))


def summarize(events, rows, sensor, start, end, probe=None):
    interval = sorted((e for e in events if start <= e[0] < end), key=lambda e: e[0])
    kinds = Counter(k for _, k, _ in interval)
    stale_since, outages = None, []
    for stamp, kind, _ in interval:
        if kind == 'stale' and stale_since is None:
            stale_since = stamp
        elif kind == 'position' and stale_since is not None:
            outages.append(stamp - stale_since)
            stale_since = None
    stale_time = sum(outages) + (end - stale_since if stale_since is not None else 0)
    ue = dict(events=kinds, stale_s=round(stale_time, 3), stale_open=stale_since is not None,
              nodes=Counter(n for _, k, n in interval if k == 'position'),
              positions=cadence([t for t, k, _ in interval if k == 'position'], start, end),
              ultrasonic=cadence([t for t, k, _ in interval if k == 'risk'], start, end))
    result = dict(start_kst=local(start), end_kst=local(end), seconds=round(end - start, 3), ue=ue)
    if rows is not None:
        result['server'] = compare(rows, interval, start, end)
    if probe is not None:
        times = [delay for t, delay in probe if start <= t < end]
        result['ssh'] = dict(completed=len(times), rtt_ms=distribution(times),
                             gt_750ms=sum(t > 750 for t in times), ge_800ms=sum(t >= 800 for t in times))
    stamp = sensor.get('timestamp')
    if number(stamp) and start <= stamp < end:
        result['esp_snapshot'] = dict(time_kst=local(stamp), status=sensor_state(sensor),
                                      report_age_at_end_ms=round((end - stamp) * 1000, 1))
    else:
        result['esp_snapshot'] = 'outside_window' if number(stamp) else 'unavailable'
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--log', type=Path, default=LOG)
    parser.add_argument('--esp', type=Path, default=ESP)
    parser.add_argument('--samples', type=Path, help='record_demo live.jsonl or time/ready/vision/esp JSONL')
    parser.add_argument('--probe', type=Path, help='existing link_probe JSON, grouped by PC receive time')
    parser.add_argument('--end', type=epoch)
    parser.add_argument('--split', type=epoch, help='compare non-overlapping before/after windows')
    span = parser.add_mutually_exclusive_group()
    span.add_argument('--start', type=epoch)
    span.add_argument('--seconds', type=float, help='default 60s, or whole file for --samples')
    args = parser.parse_args(argv)
    try:
        rows = sorted(samples(args.samples), key=lambda r: r['time']) if args.samples else None
        if rows == []:
            parser.error('no timestamped samples')
        probe = probe_times(args.probe) if args.probe else None
        bounds = None
        if rows:
            bounds = rows[0]['time'], rows[-1]['time'] + .001
        elif probe:
            bounds = probe[0][0] - probe[0][1] / 1000, probe[-1][0] + .001
        end = args.end if args.end is not None else (bounds[1] if bounds else time.time())
        start = args.start
        if start is None:
            start = bounds[0] if bounds and args.seconds is None else end - (
                args.seconds if args.seconds is not None else 60.)
        if not math.isfinite(start) or start >= end or (args.split is not None and not start < args.split < end):
            parser.error('expected start < [split <] end')
        try:
            sensor = json.loads(args.esp.read_bytes())
            if not isinstance(sensor, dict):
                sensor = {}
        except (OSError, ValueError):
            sensor = {}
        events = [e for e in ue_events(args.log) if start <= e[0] < end]
        windows = [(start, end)] if args.split is None else [(start, args.split), (args.split, end)]
        print(json.dumps([summarize(events, rows, sensor, a, b, probe) for a, b in windows],
                         ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, OSError, OverflowError) as error:
        parser.error(str(error))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
