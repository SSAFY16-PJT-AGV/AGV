import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from server.control import status
from server.tests.test_robot_observation_access import call


class JetsonCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'check.json'
        env = patch.dict(os.environ, {'AGV_JETSON_CHECK_FILE': str(self.path)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        service = Mock()
        service.snapshot.return_value = dict(robots={}, connected=False, ready=False)
        self.request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mqtt_service=service)))
        self.load = dict(action='load', shelf='N02', slot=1, item='milk', slot_id=5)
        self.unload = dict(action='unload', shelf='N06', slot=1, item='milk', slot_id=21)
        self.report = dict(robot='AGV_01', timestamp=time.time(), session='a0' * 16,
                           status='received', receipts=[self.load, self.unload])

    def snapshot(self):
        return json.loads(status(self.request).body)

    def test_opt_in_only_and_no_live_robot_inferred(self):
        self.assertEqual(self.snapshot()['jetson_check'], dict(status='waiting', timestamp=None, receipts=[]))
        self.report['timestamp'] -= 3600
        self.path.write_text(json.dumps(self.report), encoding='utf-8')
        result = self.snapshot()
        self.assertEqual(result['jetson_check'], self.report)
        self.assertEqual(result['robots'], [])
        self.assertFalse(result['connected'])
        self.assertNotIn('live', result)
        os.environ['AGV_JETSON_CHECK_FILE'] = 'check.json'
        self.assertEqual(self.snapshot()['jetson_check']['status'], 'failed')
        del os.environ['AGV_JETSON_CHECK_FILE']
        self.assertNotIn('jetson_check', self.snapshot())

    def test_reads_latest_stage_and_fixed_customer_slots(self):
        for i, product in enumerate(('milk', 'tissue', 'egg', 'juice')):
            load = dict(self.load, item=product, shelf=f'N0{i+2}', slot=4, slot_id=8+4*i)
            unload = dict(self.unload, item=product, slot=i+1, slot_id=21+i)
            for stage, size in [('waiting', 0), ('connected', 0), ('connected', 1), ('received', 2),
                                ('failed', 0), ('failed', 1), ('failed', 2)]:
                with self.subTest(item=product, stage=stage, size=size):
                    record = dict(self.report, status=stage, receipts=[load, unload][:size])
                    self.path.write_text(json.dumps(record), encoding='utf-8')
                    self.assertEqual(self.snapshot()['jetson_check'], record)

    def test_invalid_data_cannot_leak_or_keep_previous_success(self):
        valid = json.dumps(self.report)
        self.path.write_text(valid, encoding='utf-8')
        self.assertEqual(self.snapshot()['jetson_check']['status'], 'received')
        wrong_rows = [[], [self.load], [self.unload, self.load], [self.load, self.unload, self.unload]]
        wrong_rows.extend([dict(self.load, **fields), self.unload] for fields in (
            dict(slot=True), dict(slot_id=5.0), dict(item='unknown'), dict(shelf='N03'),
            dict(slot=2), dict(slot_id=1, shelf='N01'), dict(note='private'), dict(action='move')))
        wrong_rows.extend([[self.load, dict(self.unload, slot_id=22, slot=2, item=item)]
                           for item in ('milk', 'tissue')])
        wrong = [dict(session='a' * 31), dict(session='z' * 32), dict(robot='AGV_02'),
                 dict(timestamp=float('nan')), dict(timestamp=time.time()+3600), dict(timestamp=True),
                 dict(log='<b>private</b>'), dict(status='waiting'), dict(status='connected'),
                 dict(status='other'), dict(receipts={}), dict(receipts=[None, self.unload])]
        payloads = [b'\xff', b'{', b'[]', b' ' * 4096 + valid.encode(), b'{"status":"failed",' + valid[1:].encode()]
        payloads.extend(json.dumps(dict(self.report, **fields)).encode() for fields in wrong)
        payloads.extend(json.dumps(dict(self.report, receipts=rows)).encode() for rows in wrong_rows)
        for index, payload in enumerate(payloads):
            with self.subTest(index=index):
                self.path.write_bytes(payload)
                self.assertEqual(self.snapshot()['jetson_check'], dict(status='failed', timestamp=None, receipts=[]))


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_port_requires_matching_origin(self):
        from server.tests.test_order_demo_app import request
        from server.order_demo_app import app
        host = '127.0.0.1:8787'
        env = dict(AGV_ORDER_ACTION_SOURCE='synthetic', AGV_SYNTHETIC_HTTP_PORT='8787')
        with patch.dict(os.environ, env), patch.dict(app.state._state, demo=Mock()):
            self.assertEqual((await request('GET', '/order-demo/', host=host))[0], 200)
            self.assertEqual((await request('GET', '/order-demo/'))[0], 403)
            response = await request('POST', '/order-demo/api/orders',
                                     {'pickup_node': 'A', 'destination_node': 'B'},
                                     origin='http://127.0.0.1:8000', host=host)
            self.assertEqual(response[0], 403)

    async def test_local_observation_policy(self):
        with patch.dict(os.environ, {'AGV_OBSERVATION_API_TOKEN': 'x' * 32}):
            for path in ('/control/map', '/control/status'):
                self.assertEqual((await call(path))[0], 401)
                self.assertEqual((await call(path, client='192.0.2.10'))[0], 403)

    def test_only_fresh_mapped_live_positions(self):
        service = Mock()
        service.snapshot.return_value = dict(robots={}, connected=True, ready=True)
        state = dict(map_id='twin-validation-v1', pose=dict(x=100, y=220, th=45),
                     status='MOVING', battery=0.8, last_node='J01')
        observation = dict(state=state, state_received_live=True)
        sample = dict(connected=True, ready=True, received_at=10, observation=observation)
        service.twin_observation.return_value = sample
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mqtt_service=service)))

        def robot():
            return json.loads(status(request).body)['robots'][0]

        env = dict(AGV_TWIN_WEBSOCKET='1', AGV_TWIN_ROBOT_ID='sim-r1',
                   AGV_TWIN_POSE_MAP_ID='twin-validation-v1')
        with patch.dict(os.environ, env, clear=True), patch('server.control.time.monotonic', return_value=10.2):
            self.assertEqual(robot()['position']['y'], 0.22)
            sample['received_at'] = 8
            self.assertIsNone(robot()['position'])
            sample['received_at'] = 10
            observation['state_received_live'] = False
            self.assertEqual(robot()['state'], {})
            observation['state_received_live'] = True
            state['map_id'] = 'other'
            self.assertIsNone(robot()['position'])
            sample['connected'] = False
            self.assertFalse(robot()['fresh'])

    def test_live_native_peers_are_distinct_from_legacy_observation_peers(self):
        class Service:
            def snapshot(self):
                return dict(robots={}, connected=True, ready=True)

            def vision_snapshot(self):
                return {'shelf_id': 'N02', 'state': 'waiting'}

        state = SimpleNamespace(mqtt_service=Service(), twin_peers={1, 2}, vision_peers={3})
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        with patch.dict(os.environ, {}, clear=True):
            legacy = json.loads(status(request).body)
            self.assertFalse(legacy['enabled'])
            self.assertFalse(legacy['live_twin_enabled'])
            self.assertEqual(legacy['vision_peers'], 1)
            state.live_runtime = SimpleNamespace(snapshot=lambda: {'mqtt': {'connected': False, 'ready': False},
                                                                   'dispatch_enabled': True})
            actual = json.loads(status(request).body)
            self.assertFalse(actual['enabled'], 'preserve the existing simulation mapping flag')
            self.assertTrue(actual['live_twin_enabled'])
            self.assertEqual((actual['peers'], actual['vision_peers']), (2, 1))
            self.assertTrue(actual['ready'], 'retain independent legacy observer readiness')
            self.assertFalse(actual['live']['mqtt']['ready'], 'native dispatch has its own transport status')
