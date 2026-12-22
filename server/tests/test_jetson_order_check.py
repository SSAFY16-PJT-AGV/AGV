"""Exercise the controller and Jetson parser without starting SSH, MQTT or hardware."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

from agv.tools.order_receipt import Receiver
from server.control import _jetson_check
from server.tools import jetson_order_check as check


SESSION = '0123456789abcdef' * 2
TOPIC = 'agv-check/' + SESSION + '/order'


def exchange(product='milk', lane=1):
    """Feed actual controller order bytes to the non-actuating Jetson callbacks."""
    orders = list(check.orders(SESSION, product, lane))
    receiver = Receiver(check.ROOT, SESSION)
    client = Mock()
    client.subscribe.return_value = (0, 7)
    with redirect_stdout(io.StringIO()) as output:
        receiver.on_connect(client, None, {}, 0)
        receiver.on_subscribe(client, None, 7, [1])
        for order in orders:
            message = SimpleNamespace(topic=TOPIC, qos=1, retain=False, payload=check._payload(order))
            receiver.on_message(client, None, message)
    assert client.mock_calls == [call.subscribe(TOPIC, qos=1)]
    return orders, output.getvalue().encode('ascii')


class JetsonOrderCheckTests(unittest.TestCase):
    def test_all_sixteen_storage_slots_match_the_team_receiver_and_fixed_display(self):
        for i, product in enumerate(('milk', 'tissue', 'egg', 'juice')):
            shelf = 'N0' + str(i + 2)
            stop = 'D0' + str(i + 2)
            for lane in range(1, 5):
                with self.subTest(product=product, lane=lane):
                    orders, output = exchange(product, lane)
                    pick, place = orders
                    self.assertEqual([o['order_id'] for o in orders], [SESSION + '-pick', SESSION + '-place'])
                    self.assertEqual([o['released_until'] for o in orders], [stop, 'D06'])
                    self.assertEqual([pick['nodes'][0], place['nodes'][0]], ['D07', stop])
                    self.assertEqual([o['nodes'][-1] for o in orders], [stop, 'D06'])
                    ready, *responses = output.splitlines()
                    self.assertEqual(ready, b'AGV_READY')
                    rows = [check.verify(check._payload(o), json.loads(line.split(b' ', 1)[1]))
                            for o, line in zip(orders, responses)]
                    self.assertEqual(rows, [
                        dict(action='load', shelf=shelf, slot=lane, item=product, slot_id=4 + 4*i + lane),
                        dict(action='unload', shelf='N06', slot=i + 1, item=product, slot_id=21 + i)])

    def test_invalid_product_and_lane_never_produce_an_order(self):
        for product, lane in [('other', 1), ('milk', 0), ('egg', 5), ('milk', True), ('juice', 2.0)]:
            with self.subTest(product=product, lane=lane), self.assertRaises(ValueError):
                list(check.orders(SESSION, product, lane))

    def test_rejects_mismatched_identity_actions_types_and_replays(self):
        orders, output = exchange()
        payload = check._payload(orders[0])
        response = json.loads(output.splitlines()[1].split(b' ', 1)[1])
        alterations = dict(order_id='other-pick', seq=True, map_id='other@v0', digest='0' * 64,
                           action='unload', shelf='N06', slot=1.0, item='egg', extra='unexpected')
        for key, value in alterations.items():
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                check.verify(payload, dict(response, **{key: value}))
        for malformed in (None, [], {}, dict(response, slot=True), dict(response, seq=1.0)):
            with self.assertRaises(RuntimeError):
                check.verify(payload, malformed)
        with self.assertRaises(RuntimeError):
            check.verify(check._payload(orders[1]), response)

    def test_bundle_contains_the_parser_and_map_without_hardware_or_settings(self):
        with ZipFile(io.BytesIO(check.bundle())) as archive:
            files = {p for p in archive.namelist() if not p.startswith('paho/') and not p.endswith('/__init__.py')}
            self.assertEqual(files, {'agv/tools/order_receipt.py', 'agv/link/orders.py', 'agv/link/task_msgs.py',
                                     'agv/nav/navmap.py', 'agv/task/model.py', 'agv/config/perception.json',
                                     'maps/mat_ssafy_v3.json'})
            for path in ('agv', 'agv/tools', 'agv/link', 'agv/task', 'agv/nav'):
                self.assertEqual(archive.read(path + '/__init__.py'), b'')

    def test_only_two_matching_receipts_and_clean_exit_mark_dashboard_received(self):
        orders, output = exchange('juice', 4)
        ready, first, second = output.splitlines(keepends=True)
        for data, exit_code, expected, count in (
                (b'', 0, 'failed', 0), (ready, 0, 'failed', 0),
                (ready + second, 0, 'failed', 0), (ready + first + first, 0, 'failed', 1),
                (output, 1, 'failed', 2), (output, 0, 'received', 2), (output, 0, 'local', 2)):
            with self.subTest(status=expected, exit_code=exit_code, count=count), ExitStack() as stack:
                root = Path(stack.enter_context(TemporaryDirectory()))
                result = root / 'report.json'
                stack.enter_context(redirect_stdout(io.StringIO()))
                stack.enter_context(patch.dict(os.environ))
                stack.enter_context(patch.multiple(check, ROOT=root, RESULT=result, bundle=lambda: b'test',
                    orders=Mock(return_value=orders), _start=Mock(return_value=Mock(pid=9, poll=lambda: None)),
                    wait_for_ready_log=Mock(), stop_process=Mock(),
                    dotenv_values=Mock(return_value={'JETSON_01_SSH_TARGET': 'jetson@unit.invalid'})))
                stack.enter_context(patch.object(check.secrets, 'token_hex', return_value=SESSION))
                process = Mock(stdout=io.BytesIO(data))
                process.wait.return_value = exit_code
                stack.enter_context(patch.object(check.subprocess, 'Popen', return_value=process))
                client = stack.enter_context(patch.object(check.mqtt, 'Client')).return_value
                client.publish.return_value.is_published.return_value = True
                if expected == 'failed':
                    with self.assertRaises(RuntimeError):
                        check.run(local=False, settings=None, product='juice', lane=4)
                else:
                    check.run(local=expected == 'local', settings=None, product='juice', lane=4)
                    self.assertEqual(client.publish.call_args_list, [
                        call(TOPIC, check._payload(o), qos=1, retain=False) for o in orders])
                if expected == 'local':
                    self.assertFalse(result.exists())
                else:
                    report = _jetson_check(result)
                    self.assertEqual((report['session'], report['status']), (SESSION, expected))
                    self.assertEqual([r['slot_id'] for r in report['receipts']], [20, 24][:count])


if __name__ == '__main__':
    unittest.main()
