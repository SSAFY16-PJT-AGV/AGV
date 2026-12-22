"""Verify N02 occupancy on a running camera-only live server and its Unreal socket."""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.request import Request

from dotenv import dotenv_values
from websockets.sync.client import connect

from server.live_twin import PRODUCTS
from server.tools.twin_multi_test import HTTP, ROOT

MAX_WIRE_BYTES = 64 * 1024


class ProbeError(ValueError):
    """Invalid observation envelope."""


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProbeError('duplicate JSON field')
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ProbeError('nonfinite JSON number')


def _decode(raw):
    if not isinstance(raw, str) or len(raw.encode('utf-8')) > MAX_WIRE_BYTES:
        raise ProbeError('expected a bounded UTF-8 WebSocket text message')
    try:
        result = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
    except (TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise ProbeError('invalid WebSocket JSON') from exc
    if (not isinstance(result, dict) or not isinstance(result.get('type'), str)
            or not isinstance(result.get('data'), dict)
            or result.get('schema_version', '1.0') != '1.0'):
        raise ProbeError('unsupported native Unreal message envelope')
    return result


class Phase1ShelfProbe:
    """Require three fresh camera confirmations and three matching native messages."""
    def __init__(self, slot_id=5, *, product='milk', camera_id='shelf-n02-camera'):
        if type(slot_id) is not int or not 5 <= slot_id <= 8:
            raise ValueError('choose global N02 slot 5 through 8')
        if product not in PRODUCTS or not isinstance(camera_id, str) or not camera_id:
            raise ValueError('valid product and configured camera ID required')
        self.slot_id = slot_id
        self.product, self.camera_id = product, camera_id
        self.expected = (('empty', None), ('occupied', product), ('empty', None))
        self.messages = 0
        self.latest = None
        self.generation = None
        self.confirmations = []

    @property
    def complete(self):
        return len(self.confirmations) == len(self.expected)

    def accept(self, raw):
        message = _decode(raw)
        self.messages += 1
        if message['type'] in ('robot.state', 'robot.action'):
            raise RuntimeError('phase1 camera-only socket received a robot message')
        data = message['data']
        if message['type'] != 'shelf.inventory' or data.get('shelf_id') != 'SHELF_MILK':
            return
        if type(data.get('slot_index')) is not int or not 0 <= data['slot_index'] < 4:
            raise ValueError('invalid native shelf slot index')
        if data['slot_index'] != self.slot_id - 5:
            return
        occupied, product = data.get('occupied'), data.get('product_type')
        if type(occupied) is not bool or (occupied and product not in PRODUCTS.values()) or (not occupied and product is not None):
            raise ValueError('invalid native shelf.inventory payload')
        self.latest = (self.messages, data)

    def confirm(self, status):
        inventory = status['inventory']
        if (status['dispatch_enabled'] is not False or status['robots'] != {} or status['routes']
                or inventory['jobs'] or inventory['claims']):
            raise RuntimeError('phase1 requires camera-only live configuration with dispatch disabled and no jobs or robots')
        mqtt = status['mqtt']
        if self.generation is not None and mqtt['generation'] != self.generation:
            raise RuntimeError('MQTT generation changed during camera-only verification')
        if self.complete or mqtt['ready'] is not True or self.latest is None:
            return None
        row = next(row for row in inventory['slots'] if row['slot_id'] == self.slot_id)
        state, product = self.expected[len(self.confirmations)]
        wire_index, wire_data = self.latest
        prior = self.confirmations[-1] if self.confirmations else None
        stamp = row['observed_at']
        occupied = state == 'occupied'
        if (row['fresh'] is not True or row['observer'] != 'camera:' + self.camera_id
                or row['state'] != state or row['product_type'] != product
                or type(stamp) not in (int, float) or not math.isfinite(stamp)
                or wire_data['occupied'] != occupied or wire_data.get('product_type') != PRODUCTS.get(product)
                or prior is not None and (wire_index <= prior['wire_index'] or stamp <= prior['captured_at'])):
            return None
        self.generation = mqtt['generation']
        evidence = dict(state=state, product_type=product, captured_at=stamp, observer=row['observer'],
                        wire_index=wire_index, native_message=dict(wire_data))
        self.confirmations.append(evidence)
        return evidence

    def summary(self):
        return dict(passed=self.complete, mode='camera-only-native-shelf-verification',
                    camera_id=self.camera_id, shelf_id='N02', slot_id=self.slot_id, product=self.product,
                    mqtt_generation=self.generation, messages_received=self.messages,
                    confirmations=list(self.confirmations))


def run_probe(probe, *, web_port=8788, timeout=180, observation_token=None, unreal_token=None, on_step=None):
    if type(web_port) is not int or not 1 <= web_port <= 65535 or not 0 < timeout <= 3600:
        raise ValueError('invalid local port or timeout')
    http_headers = {'Authorization': 'Bearer ' + observation_token} if observation_token else {}
    ws_headers = dict(http_headers)
    origin = None
    if unreal_token is not None:
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', unreal_token):
            raise ValueError('valid Unreal authentication token required')
        ws_headers['X-AGV-Twin-Token'] = unreal_token
        origin = 'http://127.0.0.1'
    status_url = f'http://127.0.0.1:{web_port}/live/status'
    deadline = time.monotonic() + timeout
    next_status = 0
    with connect(f'ws://127.0.0.1:{web_port}/ws/digital-twin', proxy=None, origin=origin,
                 additional_headers=ws_headers, max_size=MAX_WIRE_BYTES,
                 open_timeout=min(10, timeout), close_timeout=1) as socket:
        while not probe.complete and time.monotonic() < deadline:
            try:
                probe.accept(socket.recv(timeout=.1))
            except TimeoutError:
                pass
            now = time.monotonic()
            if now < next_status:
                continue
            with HTTP.open(Request(status_url, headers=http_headers), timeout=3) as response:
                evidence = probe.confirm(json.load(response))
            if evidence is not None and on_step is not None:
                on_step(evidence)
            next_status = now + .2
    if not probe.complete:
        raise TimeoutError('camera-only shelf verification did not complete all three transitions')
    return probe.summary()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-port', type=int, default=8788)
    parser.add_argument('--slot-id', type=int, choices=range(5, 9), default=5)
    parser.add_argument('--product', choices=tuple(PRODUCTS), default='milk')
    parser.add_argument('--camera-id', default='shelf-n02-camera')
    parser.add_argument('--timeout', type=int, default=180)
    parser.add_argument('--settings', type=Path, help='controller settings for optional observation/Unreal tokens')
    parser.add_argument('--unreal-auth', action='store_true')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args(argv)
    settings = dotenv_values(args.settings.resolve(strict=True), interpolate=False) if args.settings else {}
    observation_token = os.getenv('AGV_OBSERVATION_API_TOKEN') or settings.get('AGV_OBSERVATION_API_TOKEN')
    unreal_token = None
    if args.unreal_auth:
        unreal_token = os.getenv('AGV_TWIN_UNREAL_TOKEN') or settings.get('AGV_TWIN_UNREAL_TOKEN') or ''
    probe = Phase1ShelfProbe(args.slot_id, product=args.product, camera_id=args.camera_id)
    out = args.out or ROOT / 'data' / ('phase1-shelf-' + time.strftime('%Y%m%d-%H%M%S') + '.json')
    out.parent.mkdir(parents=True, exist_ok=True)
    print(f'N02 슬롯 {args.slot_id}을 비워 두세요. 카메라 관측과 Unreal 메시지를 기다립니다.', flush=True)

    def progress(evidence):
        next_step = ('상품 마커를 슬롯에 놓아 주세요.', '상품을 제거해 주세요.', '세 단계 모두 확인했습니다.')
        print(f"{evidence['state']} 확인 · {next_step[len(probe.confirmations) - 1]}", flush=True)

    error = None
    started = datetime.now(timezone.utc).isoformat()
    try:
        run_probe(probe, web_port=args.web_port, timeout=args.timeout, observation_token=observation_token,
                  unreal_token=unreal_token, on_step=progress)
    except (Exception, KeyboardInterrupt) as exc:
        error = str(exc) or type(exc).__name__
        raise
    finally:
        report = dict(probe.summary(), started_at=started, finished_at=datetime.now(timezone.utc).isoformat())
        if error is not None:
            report.update(passed=False, error=error)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print('검증 기록:', out, flush=True)


if __name__ == '__main__':
    main()
