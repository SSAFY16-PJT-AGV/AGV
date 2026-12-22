"""Check two team orders over an isolated loopback broker, with no device actuation."""
import argparse
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import sysconfig
from threading import Timer
import time
import zipfile

from dotenv import dotenv_values
import paho.mqtt.client as mqtt

from agv.link.orders import parse
from server.field_map_planner import plan_field_route
from server.field_robot_contract import validate_field_robot_order
from server.live_inventory import LAYOUT, PRODUCT_SHELVES, SHIPPING_SLOTS
from server.order_publisher import _payload
from server.tools.live_pipeline_demo import _start
from server.tools.twin_multi_test import BROKER_SCRIPT, ROOT, isolated_environment, stop_process, wait_for_ready_log

RESULT = ROOT / 'data/jetson-order-check.json'
MODULES = ('agv/tools/order_receipt.py', 'agv/link/orders.py', 'agv/link/task_msgs.py',
           'agv/nav/navmap.py', 'agv/task/model.py', 'agv/config/perception.json', 'maps/mat_ssafy_v3.json')
# Only fixed, reviewed files are sent. No installed robot files or operating settings are changed.
BOOTSTRAP = """
from pathlib import Path
import io, runpy, sys, tempfile, zipfile
size, port, session, mode = sys.argv[1:]
if mode == 'jetson':
    model = Path('/proc/device-tree/model')
    if not model.exists() or 'jetson' not in model.read_text(errors='ignore').lower():
        sys.exit('The SSH host does not identify as a Jetson.')
payload = sys.stdin.buffer.read(int(size))
if len(payload) != int(size):
    sys.exit('Incomplete diagnostic package')
with tempfile.TemporaryDirectory(prefix='agv-receipt-') as folder:
    with zipfile.ZipFile(io.BytesIO(payload)) as package:
        package.extractall(folder)
    target = str(Path(folder) / 'agv/tools/order_receipt.py')
    sys.argv = [target, '--root', folder, '--session', session, '--port', port]
    runpy.run_path(target, run_name='__main__')
"""


def bundle():
    deps = ROOT / '.venv/jetson-check-deps'
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name in ('agv', 'agv/tools', 'agv/link', 'agv/nav', 'agv/task'):
            archive.writestr(name + '/__init__.py', '')
        for name in MODULES:
            archive.write(ROOT / name, name)
        if (deps / 'paho/mqtt/client.py').is_file():
            for source in (deps / 'paho').rglob('*.py'):
                archive.write(source, source.relative_to(deps).as_posix())
    return out.getvalue()


def orders(session, product, lane):
    if product not in SHIPPING_SLOTS or type(lane) is not int or not 1 <= lane <= 4:
        raise ValueError('품목 또는 보관 줄 번호를 확인하세요.')
    layout = json.loads((ROOT / 'maps/mat_ssafy_v3.json').read_text(encoding='utf-8'))
    ref = '{}@v{}'.format(layout['map_id'], layout['version'])
    src = next(s for s in LAYOUT.values() if s['shelf_id'] == PRODUCT_SHELVES[product] and s['slot_index'] == lane-1)
    dest = LAYOUT[SHIPPING_SLOTS[product]]
    incoming = 'E_D07'
    for phase, slot in [('pick', src), ('place', dest)]:
        route = plan_field_route(layout, map_ref=ref, incoming_edge=incoming, goal=slot['stop_node'])
        incoming = route.edge_ids[-1]
        order = dict(order_id=session + '-' + phase, seq=1, map_id=ref, nodes=list(route.nodes),
                     released_until=route.nodes[-1], action_at_end=dict(type=phase, slot_id=slot['slot_id'],
                                                                    product_type=product))
        validate_field_robot_order(order)
        yield order


def command(target, port, remote_port, size, session, *, local=False):
    args = ['-B', '-u', '-c', BOOTSTRAP, str(size), str(remote_port), session]
    if local:
        return [sys.executable, *args, 'local']
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*', target or ''):
        raise ValueError('JETSON_01_SSH_TARGET 설정을 확인하세요.')
    return ['ssh', '-T', '-o', 'StrictHostKeyChecking=yes', '-o', 'ExitOnForwardFailure=yes',
            '-o', 'ConnectTimeout=12', '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
            '-R', f'127.0.0.1:{remote_port}:127.0.0.1:{port}', target,
            shlex.join(['python3', *args, 'jetson'])]


def verify(payload, response):
    order, digest = parse(payload)
    action = order['action_at_end']
    slot = LAYOUT[action['slot_id']]
    fields = dict(action={'pick':'load', 'place':'unload'}[action['type']], item=action['product_type'],
                  shelf=slot['shelf_id'], slot=slot['slot_index'] + 1)
    expected = dict(fields, order_id=order['order_id'], seq=order['seq'], map_id=order['map_id'], digest=digest)
    if not isinstance(response, dict) or expected != response or any(type(response[k]) is not type(v) for k,v in expected.items()):
        raise RuntimeError('수신 응답의 주문·맵·칸·상품이 서버와 일치하지 않습니다.')
    return dict(fields, slot_id=slot['slot_id'])


def record(status, session, receipts):
    state = dict(status=status, timestamp=time.time(), robot='AGV_01', session=session, receipts=receipts)
    tmp = RESULT.with_suffix('.' + session + '.tmp')
    tmp.write_text(json.dumps(state), encoding='utf-8')
    os.replace(tmp, RESULT)


def run(*, local, settings, product, lane):
    session = secrets.token_hex(16)
    receipts = []

    def update(status):
        if not local:
            record(status, session, receipts)

    out = ROOT / 'data' / ('receipt-' + session)
    out.mkdir(parents=True)
    update('waiting')
    try:
        data = bundle()
        target = None if local else dotenv_values(settings, interpolate=False).get('JETSON_01_SSH_TARGET')
        test_orders = list(orders(session, product, lane))
        # Accept only the broker started below. A bind failure aborts before opening SSH.
        port = secrets.randbelow(38000) + 20000
        remote_port = port if local else secrets.randbelow(38000) + 20000
        args = command(target, port, remote_port, len(data), session, local=local)
        env = isolated_environment({k: v for k, v in os.environ.items() if not k.upper().startswith('AGV_')})
        env.update(PYTHONPATH=os.pathsep.join([str(ROOT / '.venv/broker-deps'), sysconfig.get_path('purelib')]),
                   PYTHONUTF8='1', PYTHON_DOTENV_DISABLED='1')
        print('PC 자체 시험' if local else 'Jetson 1번 · 비구동 수신 점검 · SSH 비밀번호는 이 창에만 입력하세요.', flush=True)
        with ExitStack() as stack:
            broker = _start(stack, ['-B', '-c', BROKER_SCRIPT, str(port)], env, out/'broker.log')
            wait_for_ready_log(broker, out/'broker.log', '[AGV_ISOLATED_BROKER_READY]:' + str(broker.pid), 'broker', 30)
            # Bound even blocked pipe I/O or an unanswered SSH password prompt.
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            stack.callback(process.stdout.close)
            stack.callback(process.stdin.close)
            stack.callback(stop_process, process)
            watchdog = Timer(180, stop_process, args=(process,))
            watchdog.start()
            stack.callback(watchdog.cancel)
            process.stdin.write(data)
            process.stdin.close()
            if process.stdout.readline(1024).strip() != b'AGV_READY' or broker.poll() is not None:
                raise RuntimeError('수신기 준비 실패 · SSH 로그인, 장치 모델, 터널을 확인하세요.')
            update('connected')
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311, reconnect_on_failure=False)
            os.environ['NO_PROXY'] = os.environ['no_proxy'] = '127.0.0.1,localhost'
            client.connect('127.0.0.1', port)
            client.loop_start()
            stack.callback(client.loop_stop)
            stack.callback(client.disconnect)
            for order in test_orders:
                payload = _payload(order)
                info = client.publish('agv-check/' + session + '/order', payload, qos=1, retain=False)
                info.wait_for_publish(timeout=5)
                if not info.is_published():
                    raise RuntimeError('시험 브로커 응답 없음')
                line = process.stdout.readline(2048)
                if not line.startswith(b'AGV_RECEIPT '):
                    raise RuntimeError('주문 해석 응답 없음')
                receipt = verify(payload, json.loads(line.split(b' ',1)[1]))
                receipts.append(receipt)
                if len(receipts) == 1:
                    update('connected')
                print('수신 대조 OK', receipt, flush=True)
            if process.wait(timeout=10) != 0:
                raise RuntimeError('수신기가 정상 종료되지 않았습니다.')
        update('received')
        print('주문 2건 해석 일치 · 구동 및 재고 변경 없음', flush=True)
    except BaseException:
        update('failed')
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings', type=Path, default=ROOT/'.env.pi')
    parser.add_argument('--self-test', action='store_true', help='local only, no SSH or dashboard writes')
    parser.add_argument('--product', choices=sorted(SHIPPING_SLOTS), default='milk')
    parser.add_argument('--lane', type=int, choices=range(1,5), default=1)
    args = parser.parse_args()
    run(local=args.self_test, settings=args.settings, product=args.product, lane=args.lane)


if __name__ == '__main__':
    main()
