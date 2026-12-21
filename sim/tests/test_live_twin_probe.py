from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sim.live_twin_probe import LiveTwinProbe, ProbeError, local_url, main


def wire(kind, **data):
    return json.dumps(dict(type=kind, schema_version='1.0', data=data))


def stock(shelf, product=None, *, index=0):
    data = dict(shelf_id=shelf, slot_index=index, occupied=product is not None)
    if product is not None:
        data['product_type'] = product
    return wire('shelf.inventory', **data)


def state(node, x, y, *, status='idle', carrying=None):
    return wire('robot.state', agv_id='AGV_01', current_node=node, status=status,
                mode='external', battery=None, battery_known=False,
                carrying=carrying, x=x, y=y, yaw=None)


def action(kind, shelf, *, product='Milk', index=0):
    return wire('robot.action', agv_id='AGV_01', action=kind, result='success', product_type=product,
                shelf_id=shelf, slot_index=index, order_id='order-' + kind, event_id='event-' + kind)


def scenario():
    return [state('D07', 0, .508), stock('SHELF_MILK', 'Milk'), stock('SHELF_CUSTOMER'),
            state('N02', .343, .95, status='moving'), state('D02', .343, 1.016, carrying='Milk'),
            action('grab', 'SHELF_MILK'), stock('SHELF_MILK'),
            state('N03', .693, .87, status='moving', carrying='Milk'),
            state('D06', 1.493, 1.016), action('place', 'SHELF_CUSTOMER'),
            stock('SHELF_CUSTOMER', 'Milk')]


def warehouse_scenario():
    return [state('D07', 0, .508), stock('SHELF_INPUT', 'Tissue', index=1), stock('SHELF_TISSUE'),
            state('N01', .466, .05, status='moving'), state('D01', .466, 0, carrying='Tissue'),
            action('grab', 'SHELF_INPUT', product='Tissue', index=1), stock('SHELF_INPUT', index=1),
            state('N03', .693, .87, status='moving', carrying='Tissue'),
            state('D03', .693, 1.016), action('place', 'SHELF_TISSUE', product='Tissue'),
            stock('SHELF_TISSUE', 'Tissue')]


def warehouse_milk_scenario():
    return [state('D07', 0, .508), stock('SHELF_INPUT', 'Milk'), stock('SHELF_MILK'),
            state('N01', .466, .05, status='moving'), state('D01', .466, 0, carrying='Milk'),
            action('grab', 'SHELF_INPUT'), stock('SHELF_INPUT'),
            state('N02', .343, .95, status='moving', carrying='Milk'),
            state('D02', .343, 1.016), action('place', 'SHELF_MILK'), stock('SHELF_MILK', 'Milk')]


class ProbeTest(unittest.TestCase):
    def test_two_physical_actions_and_inventory_mirror(self):
        probe = LiveTwinProbe()
        messages = scenario()
        for message in messages[:-1]:
            probe.accept(message)
        self.assertFalse(probe.complete, 'place action alone is not inventory confirmation')
        probe.accept(messages[-1])
        summary = probe.summary()
        self.assertTrue(probe.complete)
        self.assertEqual(summary['status'], 'passed')
        self.assertEqual([entry['action'] for entry in summary['actions']], ['grab', 'place'])
        self.assertEqual(summary['final_slots'], {
            'SHELF_MILK:0': {'known': True, 'occupied': False, 'product_type': None},
            'SHELF_CUSTOMER:0': {'known': True, 'occupied': True, 'product_type': 'Milk'}})
        self.assertIsNone(summary['carrying'])
        self.assertEqual(summary['last_robot_state']['current_node'], 'D06')
        self.assertEqual(summary['moving_state_samples'], 2)

    def test_warehouse_sort_tissue_second_input_slot_to_first_storage_slot(self):
        probe = LiveTwinProbe(scenario='warehouse-sort')
        for message in warehouse_scenario():
            probe.accept(message)
        self.assertTrue(probe.complete)
        summary = probe.summary()
        self.assertEqual(summary['scenario'], 'warehouse-sort')
        self.assertEqual(summary['product_type'], 'Tissue')
        self.assertEqual([(entry['shelf_id'], entry['slot_index']) for entry in summary['actions']],
                         [('SHELF_INPUT', 1), ('SHELF_TISSUE', 0)])
        self.assertEqual(summary['final_slots'], {
            'SHELF_INPUT:1': {'known': True, 'occupied': False, 'product_type': None},
            'SHELF_TISSUE:0': {'known': True, 'occupied': True, 'product_type': 'Tissue'}})
        self.assertEqual(summary['last_robot_state']['current_node'], 'D03')

    def test_warehouse_milk_first_input_slot_to_first_storage_slot(self):
        probe = LiveTwinProbe(scenario='warehouse-milk')
        for message in warehouse_milk_scenario():
            probe.accept(message)
        self.assertTrue(probe.complete)
        summary = probe.summary()
        self.assertEqual(summary['scenario'], 'warehouse-milk')
        self.assertEqual(summary['product_type'], 'Milk')
        self.assertEqual([(entry['shelf_id'], entry['slot_index']) for entry in summary['actions']],
                         [('SHELF_INPUT', 0), ('SHELF_MILK', 0)])
        self.assertEqual(summary['final_slots'], {
            'SHELF_INPUT:0': {'known': True, 'occupied': False, 'product_type': None},
            'SHELF_MILK:0': {'known': True, 'occupied': True, 'product_type': 'Milk'}})
        self.assertEqual(summary['last_robot_state']['current_node'], 'D02')

    def test_inventory_before_action_and_duplicate_actions_fail(self):
        probe = LiveTwinProbe()
        probe.accept(stock('SHELF_MILK', 'Milk'))
        probe.accept(stock('SHELF_CUSTOMER'))
        with self.assertRaisesRegex(ProbeError, 'before confirmed robot.action grab'):
            probe.accept(stock('SHELF_MILK'))
        with self.assertRaisesRegex(ProbeError, 'before confirmed robot.action place'):
            probe.accept(stock('SHELF_CUSTOMER', 'Milk'))
        with self.assertRaises(ProbeError):
            probe.accept(action('place', 'SHELF_CUSTOMER'))
        probe.accept(action('grab', 'SHELF_MILK'))
        with self.assertRaisesRegex(ProbeError, 'duplicate'):
            probe.accept(action('grab', 'SHELF_MILK'))
        with self.assertRaisesRegex(ProbeError, 'confirmed source removal'):
            probe.accept(action('place', 'SHELF_CUSTOMER'))

    def test_native_state_requires_meters_and_safe_json(self):
        probe = LiveTwinProbe()
        with self.assertRaises(ProbeError):
            probe.accept(state('D06', 1493, 1016))
        with self.assertRaises(ProbeError):
            probe.accept('{"type":"robot.state","type":"robot.action","data":{}}')
        with self.assertRaises(ProbeError):
            probe.accept(wire('robot.state', agv_id='AGV_01', current_node='D06', status='idle',
                              x=float('nan'), y=1., yaw=None, battery=None))

    def test_status_only_state_reports_unavailable_and_never_claims_position(self):
        probe = LiveTwinProbe()
        probe.accept(state('D07', 0, .508))
        unavailable = dict(agv_id='AGV_01', current_node='', status='offline', mode='external',
                           battery=None, battery_known=False, position_valid=False)
        probe.accept(wire('robot.state', **unavailable))
        self.assertEqual(probe.visited_nodes, ['D07'])
        self.assertEqual(probe.unavailable_samples, 1)
        self.assertEqual(probe.summary()['last_robot_state']['status'], 'offline')
        with self.assertRaisesRegex(ProbeError, 'status-only'):
            probe.accept(wire('robot.state', **dict(unavailable, x=.343)))

    def test_loopback_only_url_and_cli_outputs_ready_and_summary(self):
        for url in ('ws://192.0.2.1:8000/ws/digital-twin', 'ws://localhost:8000/ws/digital-twin',
                    'ws://127.0.0.1:8000/ws/elsewhere', 'ws://127.0.0.1:8000/ws/digital-twin?x=1'):
            with self.assertRaises(ProbeError):
                local_url(url)
        self.assertEqual(local_url('ws://[::1]:8000/ws/digital-twin'), 'ws://[::1]:8000/ws/digital-twin')

        class Connection:
            def __init__(self):
                self.messages = iter(scenario())

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def recv(self, timeout):
                try:
                    return next(self.messages)
                except StopIteration:
                    raise TimeoutError from None

        with tempfile.TemporaryDirectory(prefix='twin-probe-test-') as folder, \
                patch('sim.live_twin_probe.connect', return_value=Connection()) as connect, \
                redirect_stdout(io.StringIO()):
            ready = Path(folder) / 'ready'
            output = Path(folder) / 'summary.json'
            self.assertEqual(main(['--out', str(output), '--ready-file', str(ready), '--timeout', '1']), 0)
            self.assertEqual(ready.read_text(encoding='ascii'), str(os.getpid()))
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['status'], 'passed')
            self.assertIsNone(connect.call_args.kwargs['proxy'])


if __name__ == '__main__':
    unittest.main()
