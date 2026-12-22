"""One validated pose for the driving dashboard, Unreal and risk overlay."""
import asyncio
import json
import os
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from starlette.datastructures import Headers
from starlette.requests import Request

from server import control
from server.live_api import status as live_status, stream_live_twin
from server.live_twin import LiveTwin
from server.tools import field_status


class FieldProjectionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'AGV_PASSIVE_PATCH': '1',
                                                 'AGV_RISK_PHYSICAL': '1'}, clear=True))
        self.row = dict(id='AGV_01', link='ONLINE', age=.05, status='MOVING', node='N07',
                        position=dict(x=.45, y=.148, yaw=0.))
        self.last = dict(map_id='mat_ssafy_v3@v0', last_node='N07', next_node='N01', status='MOVING',
                         pose=dict(x=450., y=148., th=0.), edge=['N07', 'N01'], progress=.5, hold_ready=True)
        self.report = dict(robot=self.row, broker=True, editor=True, last=self.last, phase='TO_D01',
                           captured_at=time.time() - self.row['age'])
        station = NS(base='agv/physical-1/', status_snapshot=lambda: self.report)
        class Pi:
            vision_snapshot = Mock()

        self.pi = Pi()
        self.pi.snapshot = Mock()
        self.pi.twin_observation = Mock()
        self.pi.risk_observation = Mock()
        self.pi.snapshot.return_value = dict(connected=True, ready=True, robots={'physical-1': {}})
        self.pi.twin_observation.return_value = dict(connected=True, ready=True,
                                                    observation={}, received_at=None)
        self.pi.risk_observation.return_value = None
        conflicting = dict(robot_id='physical-1', agv_id='AGV_01', source='patch',
                           current_node='N06', x=1.493, y=.868, captured_at=time.time())
        self.pi.vision_snapshot.return_value = dict(state='waiting', tracking=dict(
            map_id='warehouse_01', state='live', robots=[conflicting]))
        self.runtime = NS(twin=LiveTwin({}), operation_logs=NS(source='live'),
                          robots={}, dispatch_enabled=False, mqtt=NS(ready=True),
                          practice_camera=self.pi.vision_snapshot, snapshot=lambda: dict(
                              inventory={'jobs': []}, source='live', dispatch_enabled=False, mqtt=dict(ready=True)))
        self.app = NS(state=NS(mqtt_service=self.pi, field_station=station, live_runtime=self.runtime))

    def dashboard(self):
        return json.loads(control.status(NS(app=self.app)).body)

    def stream(self, disconnect=False):
        messages = []
        async def receive():
            if disconnect and self.row['link'] == 'ONLINE':
                self.row['link'] = 'OFFLINE'
                raise asyncio.TimeoutError()
            return {'type': 'websocket.disconnect'}

        socket = NS(scope=dict(headers=[(b'host', b'127.0.0.1')], client=('127.0.0.1', 31042)),
                    headers=Headers(), app=self.app, accept=AsyncMock(), send_json=AsyncMock(side_effect=messages.append),
                    receive=receive)
        asyncio.run(stream_live_twin(socket, self.runtime))
        return messages

    def test_agv_and_inventory_share_one_dashboard_without_a_second_position(self):
        result = self.dashboard()
        self.assertEqual(result['live']['inventory']['jobs'], [])
        self.assertEqual(result['vision']['state'], 'waiting')
        self.assertEqual([r['current_node'] for r in result['vision']['tracking']['robots']], ['N07'])
        self.assertEqual(len(result['robots']), 1)
        self.assertEqual(result['robots'][0]['state']['status'], 'MOVING')
        self.assertEqual(result['field_phase'], 'TO_D01')
        self.assertEqual(result['robots'][0]['position']['source'], 'pose')
        self.pi.twin_observation.assert_not_called()

    def test_ue_and_risk_use_the_same_station_location_and_preserve_inventory(self):
        self.runtime.twin.inventory_snapshot([dict(slot_id=1, state='empty')])
        self.pi.risk_observation.side_effect = [None, dict(revision=1, distance=15., received_at=time.monotonic())]
        messages = self.stream()
        self.assertEqual([m['type'] for m in messages], ['shelf.inventory', 'robot.state', 'robot.risk'])
        vehicle, risk = [m['data'] for m in messages[1:]]
        self.assertEqual((vehicle['current_node'], vehicle['status']), ('N07', 'moving'))
        pose = self.dashboard()['vision']['tracking']['robots'][0]
        for key in ('x', 'y', 'yaw', 'agv_id'):
            self.assertEqual(vehicle[key], pose[key])
            self.assertEqual(risk[key], pose[key])

    def test_hud_reports_supervised_manual_control_without_enabling_dispatch(self):
        def check(expected):
            # The UE HUD polls /control/status. /live/status must agree.
            live = self.dashboard()['live']
            self.assertEqual(live['source'], 'live')
            self.assertIs(live['dispatch_enabled'], False)
            self.assertIs(live.get('manual_drive_enabled'), expected)
            request = Request(dict(type='http', app=self.app, headers=[(b'host', b'127.0.0.1')],
                                   client=('127.0.0.1', 31042)))
            native = json.loads(live_status(request).body)
            self.assertIs(native.get('manual_drive_enabled'), expected)

        check(True)
        for target, change in [(self.report, dict(editor=False)), (self.report, dict(broker=False)),
                               (self.row, dict(link='STALE')), (self.last, dict(hold_ready=False)),
                               (self.report, dict(phase='HOLDING')), (self.row, dict(status='ERROR'))]:
            with self.subTest(change=change), patch.dict(target, change):
                check(False)
        check(True)
        self.app.state.field_station = None
        check(None)

    def test_no_stale_or_unverified_position_and_no_fallback_to_pi(self):
        for change in [dict(link='OFFLINE'), dict(link='STALE'), dict(status='ERROR'),
                       dict(position=None), dict(age=4.)]:
            with self.subTest(change=change), patch.dict(self.row, change):
                self.assertEqual(self.dashboard()['vision']['tracking']['robots'], [])
                self.assertEqual(self.stream(), [])
                self.assertNotIn('N06', field_status.status(self.app.state)['camera'])
        self.report['broker'] = False
        self.assertEqual(self.stream(), [])

    def test_pi_disconnect_does_not_erase_an_independent_vehicle_link(self):
        self.pi.snapshot.return_value.update(connected=False, ready=False)
        self.runtime.mqtt.ready = False
        self.pi.vision_snapshot.return_value = None
        self.runtime.practice_camera = None
        status = field_status.status(self.app.state)
        self.assertEqual(status['pi'], 'MQTT 연결 대기')
        self.assertIn('N07', status['camera'])
        self.assertEqual(self.dashboard()['vision']['tracking']['state'], 'live')
        self.assertEqual(self.stream()[0]['data']['current_node'], 'N07')

    def test_route_anchor_wins_over_estimated_progress(self):
        self.last.update(last_node='N01', edge=['N01', 'J02'], next_node='J02')
        position = self.dashboard()['vision']['tracking']['robots'][0]
        self.assertEqual((position['current_node'], position['source']), ('N07', 'node'))

    def test_disconnect_invalidates_previous_ue_pose(self):
        self.assertEqual([m['data']['position_valid'] for m in self.stream(disconnect=True)],
                         [True, False])
        self.assertEqual(self.dashboard()['robots'], [])

    def test_verified_idle_station_feeds_both_clients_without_sending_any_order(self):
        from server.tests.test_field_station import StationTests
        case = StationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.app.state.field_station = case.station
        self.assertEqual(self.dashboard()['robots'][0]['state']['last_node'], 'D07')
        self.assertIs(self.dashboard()['live'].get('manual_drive_enabled'), True)
        pose = self.stream()[0]['data']
        self.assertEqual((pose['current_node'], pose['status'], pose['position_valid']), ('D07', 'idle', True))
        self.assertEqual(case.packets, [])

    def test_websocket_rejects_old_pose_even_with_a_new_range_sample(self):
        self.report['captured_at'] -= 8
        self.pi.risk_observation.side_effect = [None, dict(revision=2, distance=12., received_at=time.monotonic())]
        self.assertEqual(self.stream(), [])
        self.assertEqual(self.dashboard()['robots'], [])
