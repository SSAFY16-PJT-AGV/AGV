"""Run the west receiver's actual order and driving loops entirely in memory.

The synthetic camera renders the team mat through J06/J07 and then supplies
the two-colour fixture from test_west_runner. Neither pose nor distance here
is evidence of a real stop. There is no broker, device, session or editor.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, Mock, mock_open, patch
import uuid

import cv2
import numpy as np

from agv import robotcfg
from agv.link import FakeLink
from field02 import active_station, operator_console
from field02 import drive_watch, station_vehicle, west_runner, west_stop_proof
from field02.test_n03_plan import Mat, MAT, camera_example
from field02.test_west_runner import picture
from server.charge_trip import MAP
from server import field_console, field_projection
from server.field_station import FieldStation
from server.live_twin import TrackingProjection
from server.map_tracking import DisplayMap


SESSION = '0123456789abcdef'
ROBOT = 'physical-2'
DT = .05


def origin():
    """Bilateral red at the horizon, vertical stem, curved J06 right arm."""
    f = np.full((240, 320, 3), 210, np.uint8)
    f[45:54, 139:182] = (30, 40, 185)
    cv2.fillConvexPoly(f, np.int32([(157, 40), (163, 40), (176, 239), (144, 239)]), (22, 22, 22))
    x = np.arange(160)
    curve = np.column_stack([160+x, 110+55*np.exp(-x/29)])
    cv2.polylines(f, [np.rint(curve).astype(np.int32)], False, (22, 22, 22), 5)
    return f


class OfflineDriveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mat = Mat(MAT)
        for item in cls.mat.d['patches']:
            if item['node'] in ('N06', 'N03'):
                item['size'] = [150, 150]
            if item['node'] == 'N06':
                cls.start_x, cls.start_y = item['center']
        cls.mat.image = cls.mat.render()
        cls.camera = camera_example(193, 278, 2.)

    def setUp(self):
        self.now = 10.
        clock = NS(monotonic=lambda: self.now, time=lambda: self.now)
        for module in ('field02.drive_watch', 'field02.station_vehicle', 'field02.west_stop_proof',
                       'agv.nav.navigator', 'server.field_station', 'server.empty_trip'):
            self.enterContext(patch(module+'.time', clock))
        make_controller = station_vehicle.make_controller

        def bind_clock(*args, **kwargs):
            controller = make_controller(*args, **kwargs)
            controller.clock = clock.time
            self.ctl = controller
            return controller

        self.enterContext(patch.object(station_vehicle, 'make_controller', bind_clock))
        # Keep DriveWatch's real clock, generation, output and hold checks.
        # Only its background scheduler is inert under the synthetic clock.
        scheduler = Mock(wraps=drive_watch.threading, Thread=Mock())
        self.enterContext(patch.object(drive_watch, 'threading', scheduler))
        self.enterContext(patch.object(station_vehicle, 'MqttLink', side_effect=AssertionError('network')))
        self.cfg = robotcfg.resolve(robot=ROBOT).cfg
        self.jpegs = [cv2.imencode('.jpg', f)[1].tobytes() for f in (origin(), picture(0, None, 185))]
        for module, name, data in ((west_stop_proof, 'WEST_REFERENCE_SHA256', self.jpegs[0]),
                                   (west_runner, 'WEST_CENTER_SHA256', self.jpegs[1])):
            self.enterContext(patch.object(module, name, hashlib.sha256(data).hexdigest()))

        folder = MagicMock()
        file = folder.__truediv__.return_value
        file.exists.return_value = False
        file.is_file.return_value = True
        file.read_text.return_value = json.dumps(dict(session=SESSION, slot='02', robot_id=ROBOT))
        file.open = mock_open()
        with patch('server.charge_trip.Path', return_value=folder), patch('server.empty_trip.Path', return_value=folder):
            self.station = FieldStation(folder, SESSION, choose=True, slot='02')
        self.station.link = True
        self.station.client = NS(publish=self.publish)
        self.station.watchers[1] = self.now
        self.station.receive('conn', 'online', self.now)
        self.orders, self.holds, self.events, self.observations, self.packets = [], [], [], [], []
        self.link = FakeLink(ROBOT)
        self.link.hold_ready = True
        self.link.disconnect_generation = lambda: 0
        self.link.disconnect_pending = lambda: False
        self.link.poll_route_holds = self.poll_holds
        self.link.publish_observation = lambda msg: self.report('obs', msg)
        self.link.publish_event = lambda msg: self.report('event', msg)
        self.link.publish_state = lambda msg: self.report('state', msg)
        self.commands = []
        self.motors = Mock(spec=['set', 'stop'])
        self.motors.set.side_effect = lambda l, r: self.commands.append((l, r))
        self.motors.stop.side_effect = lambda: self.commands.append((0., 0.))
        self.result = dict(motion_detected=False, travel=[], reference_stop=False)
        self.scenario = None
        self.index = self.final_frame = 0
        self.distance = 0.
        self.stopped_at = None

    def publish(self, topic, payload, *, qos, retain):
        self.assertEqual((qos, retain), (1, False))
        if topic == 'agv/physical-2/order':
            self.orders.append(json.loads(payload))
            self.link.send(payload.encode('utf8'))
        else:
            self.assertEqual(topic, 'agv/physical-2/hold')
            self.holds.append(json.loads(payload))
        return NS(rc=0)

    def poll_holds(self):
        holds, self.holds = self.holds, []
        return holds

    def report(self, kind, data):
        msg = json.loads(json.dumps(data, allow_nan=False))
        if kind == 'event':
            self.assertEqual(self.commands[-1], (0., 0.))
            self.assertTrue(self.ctl.runner.center_verified)
            self.events.append(msg)
        elif kind == 'obs':
            self.observations.append(msg)
        else:
            self.assertIsNone(msg['task'])
            self.assertIsNone(msg['carrying'])
            self.assertFalse(msg['task_capabilities']['pick_place'])
        self.station.receive(kind, msg, self.now)
        self.station.tick(self.now)
        self.packets.append(json.loads(json.dumps(self.station.m.frame(self.now), allow_nan=False)))
        return True

    def issue_move(self):
        self.station.submit('이동 N03')

    def read(self):
        self.index += 1
        self.now += DT
        self.station.watchers[1] = self.now
        if not self.orders:
            f = origin()
            f[225, 245] = 200+self.index
            if self.scenario == 'unknown_start':
                f[45:54, 139:182] = 210
            if self.station.m.phase == 'READY':
                self.assertEqual(self.station.m.origin, ('N06', 'E6'))
                self.assertFalse(self.commands)
                self.issue_move()
                if self.scenario == 'early_stop':
                    self.station.operator_stop()
            return f

        if self.commands:
            self.distance += DT*sum(self.commands[-1])*.5*36.42/.271
        if self.scenario == 'stop' and self.distance > 35. and self.stopped_at is None:
            self.stopped_at = len(self.commands)
            self.station.operator_stop()
        if self.distance < 440.:
            f = self.mat.camera_view((self.start_x-self.distance, self.start_y, math.pi), self.camera)
            f[10, 10] = (self.index % 256, self.index // 256, 0)
            return f
        # At the merge, present the same synthetic view used for the unit
        # test of the #23 optical ruler. Never inject nav or arrival events.
        k = self.final_frame
        self.final_frame += 1
        if k < 12:
            return picture(self.index)
        if k < 39:
            return picture(self.index, 158+3*(k-12), 85+k-12)
        return picture(self.index, None, min(185, 112+2*max(0, k-44)),
                       missing=self.scenario == 'missing_blue')

    def drive(self, scenario=None):
        self.scenario = scenario
        proof = west_stop_proof.WestStopProof(self.jpegs[0], True, self.now)
        with patch.object(station_vehicle, 'print', create=True):
            self.ctl, frame, stamp = station_vehicle.wait_for_order(
                self, self.station.m.map, self.cfg, self.link, proof, SESSION, self.now+2.,
                (uuid.uuid4().hex, self.jpegs[1]))
        self.assertIsInstance(self.ctl.runner, west_runner.WestRunner)
        self.result['reason'] = station_vehicle.west_leg(self, self.ctl, self.motors, frame, stamp, self.result)
        return self.result['reason']

    def assert_no_completion(self):
        self.assertFalse(self.events)
        self.assertFalse(self.result['reference_stop'])
        self.assertFalse(self.ctl.book.finished)
        self.assertNotEqual(self.station.m.phase, 'PARKED')
        self.assertEqual(self.commands[-1], (0., 0.))
        self.assertFalse(self.link.tasks or self.link.shelves)

    def test_one_order_go_visual_stop_and_unreal_frame(self):
        self.assertIn('N03 reference stop', self.drive())
        self.assertEqual(len(self.orders), 1)
        order, = self.orders
        self.assertEqual(order['nodes'], ['N06', 'J06', 'J07', 'N03'])
        self.assertEqual(order['released_until'], 'N03')
        self.assertEqual(order['action_at_end'], {'type': 'none'})
        self.assertIsNone(self.ctl.tasks)
        self.assertFalse(self.link.tasks or self.link.shelves)
        self.assertTrue(self.motors.set.called)
        self.assertTrue(all((l, r) == (0., 0.) or
                            (.1 <= l <= .45 and .1 <= r <= .45 and abs(l-r) <= .28)
                            for l, r in self.commands))
        self.assertEqual(self.commands[-1], (0., 0.))
        self.assertTrue(self.result['motion_detected'] and self.result['reference_stop'])
        self.assertEqual(self.result['route_events'], ['left', 'merge', 'red'])
        self.assertEqual([o['type'] for o in self.observations], ['split', 'patch'])
        self.assertTrue(self.result['red_exit'])
        self.assertEqual(self.ctl.runner.hold_reason, 'nav_hold')
        self.assertTrue(self.ctl.book.finished)
        event, = self.events
        self.assertEqual((event['type'], event['stopped_at']), ('rear_clear', 'N03'))
        self.assertEqual(self.station.m.phase, 'PARKED')
        self.assertTrue(any(p['robots'][1]['status'] == 'MOVING' and 'N03' in p['robots'][1]['plan']
                            for p in self.packets))
        packet = self.packets[-1]
        self.assertEqual((packet['type'], packet['mode'], packet['map_id']), ('editor.v1', 'PHYSICAL', MAP))
        self.assertEqual(packet['route_check']['verdict'], 'verified')
        self.assertEqual(packet['last_confirmed'], dict(node='N03', entry='E9'))
        self.assertEqual(packet['robots'][0]['link'], 'OFFLINE')
        row = packet['robots'][1]
        self.assertEqual((row['id'], row['status'], row['node']), ('AGV_02', 'IDLE', 'N03'))
        x, y = self.station.m.geom.nodes['N03']
        self.assertEqual((row['position']['x'], row['position']['y']), (x/1000., y/1000.))

    def test_web_move_drives_and_projects_live_unreal_position(self):
        # Keep the real session, dispatch and freshness checks on a disposable journal.
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(operator_console, 'ROOT', root))
        self.enterContext(patch.dict(os.environ, AGV_JETSON_01='physical-1', AGV_JETSON_02=ROBOT))
        for module in (field_console, operator_console, field_projection):
            self.enterContext(patch.object(module, 'time', station_vehicle.time))
        folder = root / ('transit-' + 'b'*32) / ('station-' + SESSION)
        folder.mkdir(parents=True)
        config = dict(slot='02', robot_id=ROBOT, editor_port=8790, port=28949, session=SESSION)
        (folder / 'session.json').write_text(json.dumps(config), encoding='ascii')
        (folder / 'local.key').write_text('a'*64, encoding='ascii')
        active_station.activate(folder.parent, SESSION)
        station = self.station = FieldStation(folder, SESSION, choose=True, slot='02')
        station.config = config
        station.client = NS(publish=self.publish)
        station.link = True
        station.watchers[1] = self.now
        selection = ('N06', 'E6', 'N03')

        def verify_origin(origin, entry, destination):
            self.assertEqual((origin, entry, destination), selection)
            bridge.state = 'verifying'

        bridge = NS(state='standby', log=Mock(), history=lambda: [],
                    status=lambda: dict(state=bridge.state, message='offline test'), prepare=verify_origin)
        web = field_console.FieldConsole('offline_'*5, bridge, viewer_ready=lambda: True)
        with station.lock:
            plan = json.loads(web.plan(station, *selection).body)
            self.assertEqual(plan['route'], ['N06', 'J06', 'J07', 'N03'])
            self.assertTrue(plan['allow_prepare'])
            self.assertFalse(plan['allow_move'] or self.orders or self.commands)
            web.prepare(station)
        self.assertFalse(self.orders or self.commands)
        station.receive('conn', 'online', self.now)

        def web_move():
            bridge.state = 'ready'
            with station.lock:
                response = json.loads(web.move(station, '이동 N03').body)
            self.assertEqual((response['phase'], response['sent']), ('TO_N03', True))
            self.assertEqual(response['order'], self.orders[0])

        projection, messages = TrackingProjection(), []
        send_state = self.link.publish_state

        def project_state(state):
            accepted = send_state(state)
            view = field_projection.field_view(station)
            messages.extend(projection.update(view['tracking'], self.now))
            return accepted

        self.link.publish_state = project_state
        with patch.object(self, 'issue_move', web_move):
            self.assertIn('N03 reference stop', self.drive())
        self.assertEqual(len(self.orders), 1)
        self.assertTrue((folder / operator_console.MARK).is_file())
        self.assertEqual(self.orders[0]['action_at_end'], {'type': 'none'})
        self.assertFalse(self.link.tasks or self.link.shelves)
        self.assertEqual(self.commands[-1], (0., 0.))
        self.assertEqual(station.m.phase, 'PARKED')
        self.assertEqual(station.status_snapshot()['route_check']['verdict'], 'verified')
        self.assertTrue(messages)
        for message in messages:
            row = message['data']
            self.assertEqual((message['type'], row['agv_id'], row['mode']), ('robot.state', 'AGV_02', 'external'))
        poses = [m['data'] for m in messages if m['data']['position_valid']]
        self.assertEqual((poses[0]['current_node'], poses[0]['status']), ('N06', 'idle'))
        self.assertGreater(len({(p['x'], p['y']) for p in poses if p['status'] == 'moving'}), 1)
        stop = messages[-1]['data']
        self.assertTrue(stop['position_valid'])
        self.assertEqual((stop['current_node'], stop['status']), ('N03', 'idle'))
        self.assertEqual((stop['x'], stop['y']), DisplayMap().xy['N03'])

    def test_operator_stop_prevents_any_more_forward_commands(self):
        with self.assertRaisesRegex(ValueError, 'receiver not ready'):
            self.drive('stop')
        self.assertTrue(self.ctl._route_hold)
        self.assertGreater(self.stopped_at, 0)
        self.assertTrue(all(pair == (0., 0.) for pair in self.commands[self.stopped_at:]))
        self.assert_no_completion()

    def test_hold_received_before_order_commit_never_starts(self):
        with self.assertRaisesRegex(ValueError, 'receiver not ready'):
            self.drive('early_stop')
        self.assertEqual(len(self.orders), 1)
        self.assertTrue(self.ctl._route_hold)
        self.assertIsNone(self.ctl.book.current)
        self.assertFalse(self.commands or self.events)

    def test_no_west_view_no_order_or_output(self):
        with self.assertRaisesRegex(ValueError, 'red patch absent'):
            self.drive('unknown_start')
        self.assertFalse(self.commands or self.orders or self.events)

    def test_missing_optical_evidence_prevents_completion(self):
        with self.assertRaisesRegex(RuntimeError, 'N02 edge'):
            self.drive('missing_blue')
        self.assertTrue(self.ctl.runner._exit_fault)
        self.assert_no_completion()

    def test_missing_patch_message_keeps_server_unconfirmed(self):
        # Simulate local enqueue followed by loss of just the red observation.
        # A receiver stop and rear_clear alone cannot authorize the next leg.
        deliver = self.link.publish_observation
        self.link.publish_observation = lambda msg: msg['type'] == 'patch' or deliver(msg)
        self.drive()
        self.assertTrue(self.result['reference_stop'])
        self.assertEqual(self.commands[-1], (0., 0.))
        self.assertEqual(len(self.events), 1)
        self.assertNotEqual(self.station.m.phase, 'PARKED')
        self.assertIsNone(self.station.m.evidence.location)
        self.assertEqual(self.packets[-1]['route_check']['verdict'], 'match_pending_patch')
        with self.assertRaises(ValueError):
            self.station.submit('이동 N02 '+self.orders[0]['order_id'])
        self.assertEqual(len(self.orders), 1)

    def test_slow_final_frame_must_not_publish_rear_clear(self):
        step = west_runner.WestRunner.step

        def delayed(runner, frame, dt):
            pair = step(runner, frame, dt)
            if runner.center_verified:
                self.assertEqual(pair, (0., 0.))
                self.now += .151
            return pair

        with patch.object(west_runner.WestRunner, 'step', delayed):
            with self.assertRaisesRegex(RuntimeError, 'gap|expired|stale'):
                self.drive()
        self.assertTrue(self.ctl.runner.center_verified)
        self.assert_no_completion()

    def snapshot(self):
        """Capture original editor frames only after the success assertions."""
        moving = [p for p in self.packets if p['robots'][1]['status'] == 'MOVING']
        located = [p for p in moving if p['robots'][1]['position'] is not None]
        nodes = self.station.m.geom.nodes
        route = [dict(node=n, x=nodes[n][0]/1000., y=nodes[n][1]/1000.)
                 for n in self.orders[0]['nodes']]
        frames = dict(start=self.packets[0], moving=located[len(located)//2], stopped=self.packets[-1])
        return dict(simulation=True, phase=self.station.m.phase, order=self.orders[0],
                    frames=frames, motion_frames=moving, route_m=route, result=self.result,
                    observations=self.observations, events=self.events)


def demo_result():
    """Run the successful offline scenario and return JSON-compatible data.

    The editor packets keep their original PHYSICAL protocol label. They are
    simulated test output only and must never be sent to a live receiver.
    """
    case = OfflineDriveTests('test_one_order_go_visual_stop_and_unreal_frame')
    case.setUpClass()
    try:
        case.setUp()
        case.test_one_order_go_visual_stop_and_unreal_frame()
        return case.snapshot()
    finally:
        case.doCleanups()
        case.tearDownClass()


if __name__ == '__main__':
    unittest.main()
