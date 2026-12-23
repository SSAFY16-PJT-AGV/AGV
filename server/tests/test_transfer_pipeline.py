"""Manual physical-2 transfer contract on synthetic shelves and an in-memory link.

No services, MQTT sockets, Unreal process or actuators. The station runs on
temporary journals, with synthetic road events and the team's fake grip arm.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agv.link import FakeLink
from agv.link.attended import AttendedController
from agv.nav import NavMap, Navigator
from agv.tests import test_task
from agv.tests.test_link_disconnect_fence import Runner
from server.live_inventory import PlanConflict
from server.live_runtime import LiveRuntime
from server.tests.test_live_runtime import Clock, MAP, Transport, slot
from server.manual_transfer import submit


ROBOT = 'physical-2'


class TransferPipeline(unittest.TestCase):
    def test_browser_command_and_session_gate(self):
        from fastapi import Request, HTTPException
        from types import SimpleNamespace as NS
        from server.manual_transfer import state, command, preview, Instruction, Transfer
        import json
        import os
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('AGV_OBSERVATION_API_TOKEN',None)
        app=NS(state=NS(live_runtime=self.live,transfer_secret='a'*40,twin_peers={1}))
        def browser(key=b'a'*40):
            return Request(dict(type='http',scheme='http',method='POST',path='/control/transfer/command',
                app=app,client=('127.0.0.1',12345),headers=[(b'host',b'127.0.0.1:8790'),
                (b'content-type',b'application/json'),(b'origin',b'http://127.0.0.1:8790'),
                (b'x-field-session',key)]))
        snapshot=json.loads(state(browser()).body)
        self.assertTrue(snapshot['enabled'])
        self.assertEqual(len(snapshot['slots']),24)
        self.assertEqual(snapshot['slots'][0]['allowed_destinations'],[5,6,7,8])
        self.assertEqual(snapshot['slots'][20]['state'],'unknown')
        plan=json.loads(preview(browser(),Instruction(robot=ROBOT,command='운반 01 07')).body)
        self.assertEqual([p[-1] for p in plan['paths']], ['D01','D02'])
        body=Transfer(robot=ROBOT,command='운반 01 07',ticket=plan['ticket'],confirmed=True)
        with self.assertRaises(HTTPException):
            command(browser(b'wrong'),body)
        with self.assertRaises(HTTPException):
            command(browser(),body.model_copy(update=dict(confirmed=False)))
        self.assertFalse(self.live.mqtt.orders)
        accepted=json.loads(command(browser(),body).body)
        self.assertFalse(accepted['enabled'])
        self.assertEqual(accepted['jobs'][0]['status'],'picking')
        self.assertEqual(len(self.live.mqtt.orders),1)
        self.leg(0,'pick',1,'D01')
        self.leg(1,'place',7,'D02')
        final=json.loads(state(browser()).body)
        self.assertEqual(final['jobs'][0]['status'],'completed')
        self.assertEqual(final['slots'][6]['product_type'],'milk')
        self.assertEqual(len(self.live.mqtt.orders),2)

    def setUp(self):
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.clock = Clock()
        robots = {ROBOT: dict(start_node='N07', incoming_edge='E11', twin_id='AGV_02')}
        self.live = LiveRuntime(folder/'routes.db', folder/'stock.db', MAP, robots,
                                {'N01': 'source', 'N02': 'destination'}, dispatch_enabled=True,
                                manual_transfer=True, auto_observe=False, transport_factory=Transport,
                                clock=self.clock, monotonic=self.clock)
        self.addCleanup(self.live.stop)
        self.link = FakeLink(ROBOT)
        self.link.enable_route_hold = lambda: None
        self.link.poll_route_holds = lambda: []
        self.link.hold_ready = True
        self.nav = Navigator(NavMap(MAP), start='N07', hold_at_end=True)
        self.runner = Runner()
        self.executor, self.view = test_task.TestExecutor().make(['milk', 'empty', 'empty', 'empty'])
        # GripArm implements start/poll directly. Advertise its simulated grip
        # capability in the same field the live link checks on a threaded arm.
        self.executor.arm.grip_fn = self.executor.arm.start
        self.ctl = AttendedController(self.link, self.nav, MAP, start_node='N07',
                                  tasks=self.executor, clock=self.clock)
        self.ctl.attach(self.runner)
        self.live.on_message('conn', ROBOT, 'online', 1)
        self.advance()
        self.camera('N01', 'source', [slot(1, 'milk'), slot(2), slot(3), slot(4)])
        self.camera('N02', 'destination', [slot(n) for n in range(5, 9)])
        self.live.tick()
        self.assertFalse(self.live.mqtt.orders)
        self.revision, _ = self.live.twin.events_since()

    def camera(self, shelf, camera, slots, capture='initial'):
        self.clock.advance()
        self.live.on_message('vision', shelf, dict(camera_id=camera, capture_id=capture,
            captured_at=self.clock(), shelf_id=shelf, slots=slots), 1)

    def advance(self):
        self.clock.now += .05
        data = [('event', self.link.events), ('shelf', self.link.shelves),
                ('task', self.link.tasks), ('state', self.link.states)]
        offsets = [len(items) for _, items in data]
        state = self.ctl.step(self.clock())
        self.assertIsNone(self.ctl.error)
        self.assertIsNone(self.ctl.rejected)
        for (kind, items), start in zip(data, offsets):
            for payload in items[start:]:
                self.live.on_message(kind, ROBOT, payload, 1)
        return state

    def leg(self, index, action, slot_id, target):
        robot, order = self.live.mqtt.orders[index]
        self.assertEqual((robot, order['released_until']), (ROBOT, target))
        self.assertEqual(order['action_at_end'], dict(type=action, slot_id=slot_id, product_type='milk'))
        self.link.send(order)
        state = self.advance()
        self.assertEqual(state['status'], 'MOVING')
        self.assertEqual(state['carrying'], 'milk' if index else None)
        nav = self.nav
        self.assertEqual(nav.route, order['nodes'])
        nav.resumed()
        if index:
            # Simulate returning from D01 back to its parent junction.
            nav.spur_exit_side()
            nav.spur_exited(self.runner.odo)
            self.view.states = ['empty']*4
        graph = nav.m
        for node in order['nodes'][2 if index else 0:-1]:
            edge = nav.where()['edge']
            self.assertEqual(graph.edges[edge]['to'], node)
            self.runner.odo += graph.edges[edge]['len']
            kind = graph.kind_seen(node, graph.dir(edge))
            if kind == 'patch':
                nav.on_patch(graph.nodes[node]['color'], self.runner.odo)
            elif kind == 'split':
                nav.on_split(nav.choose_split(self.runner.odo), self.runner.odo)
            else:
                self.assertEqual(kind, 'merge')
                nav.on_merge(self.runner.odo)
            self.advance()
        self.assertEqual(nav.spur['state'], 'armed')
        nav.on_tee_early(self.runner.odo, nav.spur['side'])
        stop = nav.spur_arrived()
        self.assertEqual(stop['node'], target)
        self.runner.hold(stop['reason'])
        for _ in range(100):
            state = self.advance()
            if len(self.link.tasks) > index and state['status'] == 'IDLE':
                break
        self.assertEqual(self.link.tasks[index]['result'], 'done', self.link.tasks[index])
        self.assertEqual((state['last_node'], state['carrying']), (target, None if index else 'milk'))
        self.live.tick()

    def test_manual_selection_to_two_verified_legs_twin_and_log(self):
        job = submit(self.live, 1, 7)
        self.assertEqual((job['source_slot_id'], job['destination_slot_id']), (1, 7))
        self.assertEqual(len(self.live.mqtt.orders), 1)
        self.assertFalse(self.live.operation_logs.query()['logs'])
        self.leg(0, 'pick', 1, 'D01')
        self.assertEqual(len(self.live.mqtt.orders), 2, self.live.last_error)
        self.leg(1, 'place', 7, 'D02')
        snapshot = self.live.inventory.snapshot()
        self.assertEqual(snapshot['jobs'][0]['state'], 'completed')
        self.assertFalse(snapshot['claims'])
        self.assertFalse(self.live.routes.active())
        self.assertEqual(self.live.routes.idle()[ROBOT]['node'], 'D02')
        self.assertEqual(snapshot['slots'][0]['state'], 'empty')
        self.assertEqual(snapshot['slots'][6]['product_type'], 'milk')
        self.assertEqual(self.view.states, ['empty', 'empty', 'milk', 'empty'])
        messages = self.live.twin.events_since(self.revision)[1]
        actions = [m['data'] for m in messages if m['type'] == 'robot.action']
        self.assertEqual([(a['agv_id'], a['action'], a['result']) for a in actions],
                         [('AGV_02', 'grab', 'success'), ('AGV_02', 'place', 'success')])
        logs = self.live.operation_logs.query()['logs']
        self.assertEqual([row['event_type'] for row in logs],
                         ['DEPARTURE', 'ARRIVAL', 'PICK_SUCCESS', 'DEPARTURE', 'ARRIVAL', 'PLACE_SUCCESS'])
        self.assertEqual({row['agv_id'] for row in logs}, {'AGV_02'})

    def test_wrong_slot_or_duplicate_request_cannot_enqueue(self):
        with self.assertRaises(PlanConflict):
            submit(self.live, 2, 7)
        self.assertFalse(self.live.mqtt.orders)
        submit(self.live, 1, 7)
        with self.assertRaises(PlanConflict):
            submit(self.live, 1, 8)
        self.assertEqual(len(self.live.mqtt.orders), 1)
        self.assertFalse(self.live.operation_logs.query()['logs'])

    def test_expired_destination_after_pick_cannot_release_place(self):
        job = submit(self.live, 1, 7)
        self.clock.now += 6.
        self.leg(0, 'pick', 1, 'D01')
        self.assertEqual(len(self.live.mqtt.orders), 1)
        self.assertEqual(self.live.inventory.get_job(job['job_id'])['state'], 'unknown')
        messages = self.live.twin.events_since(self.revision)[1]
        self.assertEqual([m['data']['action'] for m in messages if m['type'] == 'robot.action'], ['grab'])
        self.assertFalse(any(row['event_type'].startswith('PLACE')
                             for row in self.live.operation_logs.query()['logs']))


if __name__ == '__main__':
    unittest.main()
