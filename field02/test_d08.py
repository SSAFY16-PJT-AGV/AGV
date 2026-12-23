"""Offline D08 departure. No network, camera, serial, motor or arm access.

The T crossing, line reacquisition, mainline observations and stop are
fixtures. The controller, web approval, order and state handlers are real.
"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from fastapi import HTTPException

from agv import robotcfg
from agv.link import FakeLink
from agv.nav import NavMap
from agv.spur_start import SpurNavigator
from field02 import test_web_bridge as harness
from field02.station_vehicle import await_mapped, check_mapped, mapped_controller
from field02.team_steering import TeamRunner
from server.charge_trip import RAW, plan_trip, start_edge


NODES = ['D08', 'N08', 'N06', 'J06', 'J07', 'N03']
ENTRY = NavMap(RAW).entry_at('D08')['id']
PLAN = ['D08', ENTRY, NODES]


class D08Trip(unittest.TestCase):
    # Use the offline ASGI harness without inheriting unrelated test cases.
    call = harness.WebBridgeTests.call
    standby = harness.WebBridgeTests.standby
    report = harness.WebBridgeTests.report

    def setUp(self):
        harness.WebBridgeTests.setUp(self)
        self.link = FakeLink('physical-2')
        self.link.hold_ready = True
        self.link.disconnect_pending = lambda: False
        self.messages = []

        def emit(kind, data):
            self.messages.append((kind, json.loads(json.dumps(data))))
            return True

        self.link.publish_observation = lambda data: emit('obs', data)
        self.link.publish_event = lambda data: emit('event', data)
        self.link.publish_state = lambda data: emit('state', data)
        self.cfg = robotcfg.resolve(robot='physical-2').cfg
        self.graph = self.svc.m.map
        self.now = 20.

    def controller(self, plan):
        return mapped_controller(self.graph, self.cfg, self.link, harness.SESSION, plan)

    def test_wrong_entry_wrong_exit_and_unapproved_spurs_are_refused(self):
        for plan in (['D08', 'E5', NODES], ['D08', ENTRY, ['D08', 'N08']],
                     ['D08', ENTRY, ['D08', 'N08', 'N05']],
                     ['D08', ENTRY, ['D08', 'N06', 'J06', 'J07', 'N03']],
                     ['D06', 'E_D06', ['D06', 'N06', 'J06', 'J07', 'N03']]):
            with self.subTest(plan=plan), self.assertRaises(RuntimeError):
                self.controller(plan)
        self.svc.client.publish.assert_not_called()

    def test_web_refuses_outbound_spur_or_different_release(self):
        self.standby()
        for choice in (('D08', ENTRY + '~r', 'N03'), ('D08', ENTRY, 'N06'),
                       ('N08', 'E5', 'D08')):
            with self.subTest(choice=choice), self.assertRaises(HTTPException):
                self.call('plan', selection=choice)
        self.assertEqual(self.child.stdin.getvalue(), b'')
        self.svc.client.publish.assert_not_called()

    def _approve(self):
        self.standby()
        plan = self.call('plan', selection=('D08', ENTRY, 'N03'))
        self.assertEqual(plan['route'], NODES)
        self.assertTrue(plan['allow_prepare'])
        self.call('prepare')
        opcode, trial, raw = self.child.stdin.getvalue().decode().strip().split(' ', 2)
        self.assertEqual((opcode, trial), ('VERIFY', self.b.trial))
        self.assertEqual(json.loads(raw), PLAN)
        self.ctl = self.controller(json.loads(raw))
        self.r, self.nav = self.ctl.runner, self.ctl.nav
        self.assertIsInstance(self.nav, SpurNavigator)
        self.assertIsInstance(self.r, TeamRunner)
        self.assertEqual(self.nav.departure.phase, 'ready')
        self.assertFalse(check_mapped(self.ctl))
        row = self.ctl.state(self.now)
        self.assertEqual((row['status'], row['last_node'], row['dir'], row['pose']['src']),
                         ('IDLE', 'D08', None, 'start'))
        self.assertEqual(start_edge(self.graph, self.ctl.geom, 'D08', row['pose']), ENTRY)
        self.svc.receive('conn', 'online', self.now)
        self.svc.receive('state', row, self.now)
        self.assertFalse(self.call()['allow_move'])
        self.svc.client.publish.assert_not_called()
        self.b._line('FIELD_READY ' + trial)
        ready = self.call()
        self.assertTrue(ready['allow_move'], ready.get('reason'))
        order = self.call('command', '이동 N03')['order']
        self.assertEqual(order, plan_trip(harness.SESSION, 'D08', ENTRY, ['N03'])[1])
        self.assertEqual(order, self.ctl.expected)
        self.svc.client.publish.assert_called_once()
        topic, body = self.svc.client.publish.call_args.args
        self.assertEqual(topic, 'agv/physical-2/order')
        self.link.send(body.encode())
        self._cycle()
        self.b._line('FIELD_ACCEPTED ' + trial)
        self.assertEqual((self.nav.route, self.nav.target, self.ctl.n_orders), (NODES, 'N03', 1))
        self.assertEqual((self.nav.departure.edge, self.nav.departure.side), ('E6', 'left'))
        self.assertFalse(self.call()['allow_move'])

    def _cycle(self, dt=.25):
        self.now += dt
        state = self.ctl.step(self.now)
        self.assertTrue(check_mapped(self.ctl))
        self.svc.watchers[1] = self.now
        for kind, data in self.messages:
            self.svc.receive(kind, data, self.now)
        self.messages.clear()
        self.svc.tick(self.now)
        self.assertNotIn(self.svc.m.phase, ('STOP', 'HOLDING', 'FAILED'), self.svc.m.reason)
        return state

    def test_disconnect_before_departure(self):
        self._approve()
        self.link.disconnect_pending = lambda: True
        with self.assertRaises(RuntimeError):
            check_mapped(self.ctl)
        self.assertEqual(self.r._sent, (0., 0.))

    @staticmethod
    def _camera(i):
        """Sky-blue patch and T bar slide down and leave the field of view."""
        frame = np.full((240, 320, 3), 220 + i % 3, dtype=np.uint8)
        shift = 8 * max(0, i - 2)
        frame[148+shift:, :] = (225, 180, 45)
        frame[202+shift:222+shift, :] = 42
        frame[222+shift:, 129:184] = 42
        return frame

    def test_frozen_image_blocks_motion(self):
        self._approve()
        image = self._camera(0)
        self.assertTrue(self.nav.departure.aligned(image))
        self.assertEqual(self.r.step(image, .1), (0., 0.))
        self.assertEqual(self.r.step(image.copy(), .1), (0., 0.))
        self.assertTrue(self.r.finished)
        self.assertEqual(self.r.odo, 0.)
        with self.assertRaises(RuntimeError):
            check_mapped(self.ctl)

    def test_receiver_requires_five_stationary_frames_before_order(self):
        order = plan_trip(harness.SESSION, 'D08', ENTRY, ['N03'])[1]
        frames = [self._camera(i % 3) for i in range(6)]
        n = 0

        def read():
            nonlocal n
            n += 1
            if n == 6:
                self.assertEqual(len(self.messages), 1)
                kind, report = self.messages.pop()
                self.assertEqual((kind, report['status'], report['last_node']), ('state', 'IDLE', 'D08'))
                self.link.send(order)
            else:
                self.assertFalse(self.messages)
            return frames[n-1]

        with patch('field02.station_vehicle.time', SimpleNamespace(monotonic=lambda: 20.)):
            ctl, frame, _ = await_mapped(SimpleNamespace(read=read), self.graph, self.cfg,
                                         self.link, harness.SESSION, self.b.trial, PLAN, 21.)
        self.assertTrue(check_mapped(ctl))
        self.assertTrue(np.array_equal(frame, frames[-1]))
        self.assertEqual(ctl.runner._sent, (0., 0.))
        self.assertEqual(ctl.nav.departure.phase, 'ready')

    def test_d08_n08_pivot_and_mainline_arrival(self):
        self._approve()
        dep, nav, r = self.nav.departure, self.nav, self.r
        self.assertEqual(dep.pivot_at, self.graph.spur_length('D08') + 110.)
        progress = []
        for i in range(70):
            cmd = r.step(self._camera(i), .1)
            self.assertFalse(r.finished, r.finish_reason)
            state = self._cycle(.1)
            if r.state == 'pivot':
                self.assertEqual(cmd, (0., 0.))
                break
            self.assertEqual(cmd, (0., 0.) if i < 2 else (.3, .3))
            if i >= 2:
                self.assertEqual((state['edge'], state['pose']['src']), (['D08', 'N08'], 'spur'))
                progress.append(state['progress'])
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[0], 0.)
        self.assertGreater(progress[-1], .95)
        self.assertLessEqual(abs(r.odo - dep.pivot_at), r.speed_mm_s * .1)
        self.assertEqual((r.state, r._piv['kind'], r._piv['side']), ('pivot', 'spur_out', 'left'))
        with patch.dict(r._piv, side='right'), self.assertRaises(RuntimeError):
            check_mapped(self.ctl)
        self.assertEqual((state['last_node'], state['next_node']), ('N08', None))
        self.assertEqual(nav._route_pos, 1)
        # Lose the transverse line, then acquire the new centre on two rows.
        for i in range(6):
            frame = np.full((240, 320, 3), 206 + 6 * i, dtype=np.uint8)
            if i >= 4:
                frame[:, 153:168] = 22
            self.assertEqual(r.step(frame, .1), (-.22, .22) if i < 5 else (0., 0.))
            self._cycle(.1)
        self.assertIsNone(nav.departure)
        self.assertIsNone(nav.spur)
        self.assertEqual((r.state, nav.where()['edge']), ('follow', 'E6'))
        obs = r.route_observations
        for eid, node in zip(('E6', 'E7', 'E8', 'E9'), NODES[2:]):
            self.assertEqual(nav.where()['edge'], eid)
            r.odo += self.graph.edges[eid]['len']
            if node == 'J06':
                self.assertEqual(nav.choose_split(r.odo), 'left')
                nav.on_split('left', r.odo)
                obs.row([110., 210.], True)
                obs.row([112.], True)
                obs.split('left', 'left')
            elif node == 'J07':
                nav.on_merge(r.odo)
            else:
                color = self.graph.nodes[node]['color']
                nav.on_patch(color, r.odo)
                obs.patch(color)
            request = nav.pop_stop()
            if node == 'N03':
                self.assertEqual((request['node'], request['reason']), ('N03', 'nav_hold'))
                r.odo = request['pos']
                self.assertTrue(r.hold('nav_hold'))
            else:
                self.assertIsNone(request)
            final = self._cycle()
        self.assertTrue(self.ctl.book.finished)
        self.assertEqual((final['status'], final['last_node'], self.svc.m.phase), ('IDLE', 'N03', 'PARKED'))
        self.assertEqual(self.svc.m.route_check['verdict'], 'verified')
        self.assertFalse(self.link.tasks)
        self.svc.client.publish.assert_called_once()
        self.b._line(self.report(action='server_map', nodes=NODES))
        evidence = self.record.call_args.args[0]
        self.assertEqual(evidence['target'], 'N03')
        self.assertFalse(evidence['reached_confirmed'])


if __name__ == '__main__':
    unittest.main()
