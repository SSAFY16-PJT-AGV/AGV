"""Single-process field controller. No physical I/O or installed devices."""
import asyncio
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from server import main
from server.tests import test_field_station as fixtures


class IntegratedStationTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.StationTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        self.station = case.station

    def test_reports_and_orders_use_one_station(self):
        before = self.station.status_snapshot()
        self.assertEqual((before['phase'], before['robot']['node']), ('READY', 'D07'))
        self.assertTrue(before['editor'])
        self.station.submit('이동 N01')
        self.assertFalse(before['sent'])
        self.assertTrue(self.station.status_snapshot()['sent'])

    def test_tower_cannot_spoof_vehicle_even_when_receiver_disconnects(self):
        other = dict(state={'status': 'MOVING'})
        snapshot = dict(robots={'physical-1': other, 'physical-2': other}, connected=True, ready=True)
        state = SimpleNamespace(field_station=self.station, mqtt_service=SimpleNamespace(snapshot=lambda: snapshot))
        view = main.robot_snapshot(state)
        self.assertEqual(view['robots']['physical-1']['state']['last_node'], 'D07')
        self.assertEqual(snapshot['robots']['physical-1'], other)
        self.station.receive('conn', 'offline', time.monotonic())
        after = main.robot_snapshot(state)
        self.assertEqual(after['robots']['physical-2'], other)
        self.assertFalse(after['robots']['physical-1']['state_received_live'])
        self.assertIsNone(after['robots']['physical-1']['state'])

    def test_cannot_start_competing_live_publisher(self):
        class Runtime:
            robots = {}
            dispatch_enabled = False
            auto_observe = False
            def start(self):
                raise AssertionError('must reject before starting publishers')
            def stop(self):
                pass

        async def startup():
            async with main.lifespan(main.app):
                self.fail('unsafe configuration')
        for option, value in [('dispatch_enabled', True), ('auto_observe', True),
                              ('robots', {'physical-1': {}})]:
            runtime = Runtime()
            setattr(runtime, option, value)
            with self.subTest(option=option), patch.dict(os.environ, dict(
                    AGV_FIELD_SESSION='1', AGV_JETSON_01='physical-1', AGV_TRANSIT_FOLDER=str(self.case.path))):
                with patch.object(main, 'load_live_runtime', return_value=runtime), \
                        patch.object(main, 'start_mqtt', return_value=SimpleNamespace(vision_snapshot=None)), \
                        patch.object(main, 'stop_mqtt'):
                    with self.assertRaisesRegex(ValueError, 'passive'):
                        asyncio.run(startup())

    def test_monitor_fails_closed_on_bad_or_stale_view(self):
        from server.field_monitor import FieldMonitor
        monitor = FieldMonitor(8790)
        pkt = self.station.m.frame(time.monotonic())
        now = time.monotonic()
        monitor.accept(pkt, now, pkt['sent_at'])
        self.assertTrue(monitor.latest(now))
        self.assertIsNone(monitor.latest(now + .61))
        for change in (dict(mode='REPLAY'), dict(sent_at=pkt['sent_at'] - 2),
                       dict(map_id='foreign'), dict(robots=[])):
            with self.assertRaises(ValueError):
                monitor.accept(dict(pkt, **change), now, pkt['sent_at'])
        pkt['robots'][0]['position']['x'] = float('nan')
        with self.assertRaises(ValueError):
            monitor.accept(pkt, now, pkt['sent_at'])

    def test_no_vehicle_or_session_in_passive_mode(self):
        async def startup():
            async with main.lifespan(main.app):
                self.assertIsNone(main.app.state.field_station)
        with patch.dict(os.environ, {}, clear=True), patch.object(main, 'start_mqtt'), \
                patch.object(main, 'stop_mqtt'):
            asyncio.run(startup())
