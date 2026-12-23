"""Supervise one bound vehicle with local fixtures and fake MQTT only."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from server.empty_trip import MAP
from server.field_projection import field_view
from server.integrated_station import configured_station
from server.live_risk import LiveRisk
from server.live_twin import TrackingProjection
from server.tools import field_session, field_status, session_ssh
from server.transit_identity import check_binding, transit_robot


class TransitIdentityTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.config = dict(session='0123456789abcdef', host='127.0.0.1', port=28949, editor_port=8790,
                           slot='02', robot_id='physical-2')
        (self.folder / 'session.json').write_text(json.dumps(self.config), encoding='utf8')
        broker = self.folder / 'unused-mosquitto.exe'
        broker.touch()
        self.enterContext(patch.dict(os.environ, {'AGV_TRANSIT_MOSQUITTO': str(broker)}, clear=True))
        # Render only the local ACL and broker templates. Do not execute the PowerShell script.
        script = (Path(__file__).parents[1] / 'New-TransitSession.ps1').read_text('utf8')
        for name in ('mosquitto.conf', 'transit.acl'):
            template = script.split('Save-TransitFile ' + name + ' @"\n', 1)[1].split('\n"@', 1)[0]
            text = template.replace('$Port', '28949').replace('$ip', '127.0.0.1').replace('$robotId', 'physical-2')
            (self.folder / name).write_text(text, encoding='utf8')
        self.devices = dict(PI_SSH_TARGET='test@pi.invalid', PI_MQTT_PORT='1883',
                            JETSON_02_SSH_TARGET='test@two.invalid', AGV_JETSON_02='physical-2')
        self.session = dict(AGV_SESSION_SSH='test-ssh', SSH_AUTH_SOCK='fake')
        self.transit = field_session.transit_environment(self.folder, slot='02')
        self.runtime = NS(robots={}, dispatch_enabled=False, auto_observe=False,
                          operation_logs=NS(source='live'), mqtt=NS(ready=True))

    def workers(self):
        return field_session.services('live', self.devices, self.session, 'token', transit=self.transit)

    def station(self):
        os.environ.update(self.workers()[1].env)
        return configured_station(self.runtime)

    def test_explicit_slot_controls_only_one_api_and_one_sensor(self):
        self.session.update(AGV_TRANSIT_SLOT='01', AGV_RISK_SLOT='01', AGV_JETSON_01='physical-1')
        tunnel, api, sensor = self.workers()
        self.assertFalse(api.restart)
        self.assertEqual(api.env['AGV_JETSON_02'], 'physical-2')
        self.assertEqual((api.env['AGV_TRANSIT_SLOT'], api.env['AGV_RISK_SLOT']), ('02', '02'))
        self.assertNotIn('AGV_JETSON_01', api.env)
        self.assertEqual(sensor.cmd[-3:], ['--session', '--slot', '02'])
        self.assertEqual(sensor.env['AGV_SENSOR_TARGET'], 'test@two.invalid')
        self.assertEqual(sensor.env['AGV_SENSOR_SLOT'], '02')
        self.assertNotIn('AGV_TRANSIT_FOLDER', sensor.env)
        self.assertNotIn('AGV_SENSOR_TARGET', tunnel.env)
        with patch('sys.argv', ['field_session', 'integrated', '--transit-folder', str(self.folder),
                                '--slot', '02']), patch.object(field_session, 'live') as live:
            self.assertEqual(field_session.main(), 0)
            live.assert_called_once_with('live', transit=self.transit)
        with patch('sys.argv', ['field_session', 'register', '--slot', '02']), patch.object(session_ssh, 'setup') as setup:
            self.assertEqual(field_session.main(), 0)
            setup.assert_called_once_with(slot='02')

    def test_missing_or_conflicting_device_is_rejected(self):
        for change in (dict(JETSON_02_SSH_TARGET=''), dict(AGV_JETSON_02=None),
                       dict(AGV_JETSON_02='physical-1'), dict(AGV_JETSON_01='physical-2'),
                       dict(JETSON_01_SSH_TARGET='other@two.invalid'), dict(PI_SSH_TARGET='pi@two.invalid')):
            with self.subTest(change=change), patch.dict(self.devices, change), self.assertRaises(ValueError):
                self.workers()
        with patch.dict(self.devices):
            del self.devices['AGV_JETSON_02']
            with self.assertRaises(ValueError):
                self.workers()

    def test_session_slot_acl_and_environment_must_agree(self):
        check_binding({}, '01')
        for slot in ('2', '03', ' 02', '', None):
            with self.assertRaises(ValueError):
                transit_robot(slot)
        for config in ({}, {'slot': '02'}, dict(self.config, robot_id='physical-1')):
            with self.assertRaises(ValueError):
                check_binding(config, '02')
        with self.assertRaises(ValueError):
            field_session.transit_environment(self.folder)
        os.environ.update(self.workers()[1].env)
        for change in (dict(AGV_JETSON_02='physical-1'), dict(AGV_TRANSIT_SLOT='01'),
                       dict(AGV_RISK_SLOT='01'), dict(AGV_RISK_PHYSICAL='0')):
            with self.subTest(change=change), patch.dict(os.environ, change), self.assertRaises(ValueError):
                configured_station(self.runtime)
        self.runtime.dispatch_enabled = True
        with self.assertRaises(ValueError):
            configured_station(self.runtime)
        self.runtime.dispatch_enabled = False
        acl = self.folder / 'transit.acl'
        acl.write_text(acl.read_text('utf8').replace('physical-2', 'physical-1', 1), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'ACL'):
            configured_station(self.runtime)
        with self.assertRaisesRegex(ValueError, 'ACL'):
            field_session.transit_environment(self.folder, slot='02')

    def test_only_slot_two_telemetry_can_authorize_position_sensor_order_and_hold(self):
        station = self.station()
        station.client = Mock()
        station.client.publish.return_value.rc = 0
        station.link = True

        def report(topic, payload):
            raw = payload if isinstance(payload, str) else json.dumps(payload)
            station._on_message(station.client, None, NS(topic=topic, payload=raw.encode(), retain=False, dup=False))

        idle = dict(robot_session='abc0123456789def', map_id=MAP, ts=1, order_id=None, seq=None,
                    released_until=None, status='IDLE', last_node='D07', edge=None, next_node=None,
                    error=None, rejected=None, task=None, carrying=None, obs_id=0, hold_ready=True,
                    pose=dict(x=0., y=508., th=0., src='start'))
        report('agv/physical-1/conn', 'online')
        report('agv/physical-1/state', idle)
        self.assertEqual(station.m.phase, 'WAIT')
        report('agv/physical-2/conn', 'online')
        report('agv/physical-2/state', idle)
        now = time.monotonic()
        packet = station.m.frame(now)
        self.assertEqual([r['link'] for r in packet['robots']], ['OFFLINE', 'ONLINE'])
        station.view.accept(packet, now, packet['sent_at'])
        with self.assertRaises(ValueError):
            station.view.accept(dict(packet, robots=[dict(packet['robots'][0], link='ONLINE'),
                                                      packet['robots'][1]]), now, packet['sent_at'])
        self.assertEqual(station.status_snapshot()['robot']['id'], 'AGV_02')
        tracking = field_view(station)['tracking']
        pose, = tracking['robots']
        self.assertEqual((pose['robot_id'], pose['agv_id'], pose['current_node']), ('physical-2', 'AGV_02', 'D07'))
        service = Mock()
        service.snapshot.return_value = dict(ready=True)
        service.risk_observation.return_value = None
        projection = TrackingProjection()
        projection.update(tracking, time.time())
        risk = LiveRisk(self.runtime, service, projection, supervised=True)
        service.risk_observation.return_value = dict(revision=1, distance=12., received_at=now)
        self.assertEqual(risk.update(tracking)['data']['agv_id'], 'AGV_02')
        status = field_status.status(NS(field_station=station, live_runtime=self.runtime, mqtt_service=service))
        self.assertIn('D07', status['camera'])
        self.assertEqual(status['sensor'], '12.0 cm')
        service.risk_observation.assert_called_with('physical-2')
        station.client.publish.assert_not_called()
        order = station.submit('이동 N01')
        self.assertEqual(order['action_at_end'], {'type': 'none'})
        station.operator_stop()
        sent = station.client.publish.call_args_list
        self.assertEqual([call.args[0] for call in sent], ['agv/physical-2/order', 'agv/physical-2/hold'])
        self.assertTrue(all(call.kwargs == dict(qos=1, retain=False) for call in sent))
        self.assertEqual(json.loads(sent[1].args[1])['robot_session'], idle['robot_session'])
        report('agv/physical-2/conn', 'offline')
        station.submit('초기화')
        self.assertEqual((station.m.slot, station.base), ('02', 'agv/physical-2/'))
        report('agv/physical-2/conn', 'online')
        report('agv/physical-2/state', idle)
        self.assertEqual(station.m.phase, 'WAIT')
