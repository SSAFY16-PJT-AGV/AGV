"""Late Unreal viewers and interrupted transfers on a socket-free ASGI channel."""
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import WebSocket

from server.live_api import stream_live_twin
from server.live_twin import LiveTwin
from server.map_tracking import TTL
from server.tests import test_transfer_pipeline as pipeline
from server.tests.test_live_mqtt import robot_state, task_result


ROBOT = 'physical-2'


def connect(runtime):
    """Drive one handshake and snapshot, then immediately disconnect in memory."""
    app = SimpleNamespace(state=SimpleNamespace(twin_peers=set()))
    events = iter(['websocket.connect', 'websocket.disconnect'])
    messages = []

    async def receive():
        return {'type': next(events)}

    async def send(event):
        if event['type'] == 'websocket.send':
            messages.append(json.loads(event['text']))
        elif event['type'] != 'websocket.accept':
            raise AssertionError(event['type'])

    async def immediate(awaitable, timeout):
        return await awaitable

    scope = dict(type='websocket', app=app, client=('127.0.0.1', 1234),
                 headers=[(b'host', b'localhost')])
    channel = WebSocket(scope, receive, send)
    with patch.dict(os.environ, {}, clear=True), patch('server.live_api.asyncio.wait_for', immediate):
        # All ASGI I/O above completes synchronously. No asyncio loop or
        # socketpair is needed, even for the WebSocket handshaking code.
        try:
            stream_live_twin(channel, runtime).send(None)
        except StopIteration:
            pass
        else:
            raise AssertionError('unexpected external wait')
    if app.state.twin_peers:
        raise AssertionError('disconnected viewer remained registered')
    return messages


def snapshot(messages):
    if any(m['type'] == 'robot.action' for m in messages):
        raise AssertionError('an old action was replayed')
    [state] = [m['data'] for m in messages if m['type'] == 'robot.state']
    stock = {(m['data']['shelf_id'], m['data']['slot_index']): m['data']
             for m in messages if m['type'] == 'shelf.inventory'}
    return state, stock


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.twin = LiveTwin({ROBOT: 'AGV_02'}, clock=lambda: self.now)
        self.report = dict(robot_state(), status='IDLE', task=None, carrying='milk')

    def test_in_memory_websocket_rejoins_between_verified_pick_and_place(self):
        transfer = pipeline.TransferPipeline()
        self.addCleanup(transfer.doCleanups)
        transfer.setUp()
        live = transfer.live
        pipeline.submit(live, 1, 7)
        before, stock = snapshot(connect(live))
        self.assertFalse(before['carrying_confirmed'])
        self.assertEqual(stock['SHELF_INPUT', 0]['product_type'], 'Milk')
        transfer.leg(0, 'pick', 1, 'D01')
        revision, _ = live.twin.events_since()
        for _ in range(2):
            carrying, stock = snapshot(connect(live))
            self.assertEqual(carrying['agv_id'], 'AGV_02')
            self.assertEqual((carrying['carrying_confirmed'], carrying['carrying']), (True, 'Milk'))
            self.assertFalse(stock['SHELF_INPUT', 0]['occupied'])
            self.assertFalse(stock['SHELF_MILK', 2]['occupied'])
        self.assertEqual(live.twin.events_since(revision), (revision, []))
        self.assertEqual(len(live.mqtt.orders), 2)
        transfer.leg(1, 'place', 7, 'D02')
        empty, stock = snapshot(connect(live))
        self.assertEqual((empty['carrying_confirmed'], empty['carrying']), (True, None))
        self.assertEqual(stock['SHELF_MILK', 2]['product_type'], 'Milk')
        history = live.twin.events_since(transfer.revision)[1]
        self.assertEqual([m['data']['action'] for m in history if m['type'] == 'robot.action'],
                         ['grab', 'place'])
        self.assertEqual(len(live.mqtt.orders), 2)

    def test_action_and_slot_snapshot_are_consistent_even_before_inventory_refresh(self):
        self.twin.inventory_snapshot([dict(slot_id=5, state='occupied', product_type='milk')])
        self.twin.robot_state(ROBOT, self.report)
        revision, entries = self.twin.events_since()
        state, stock = snapshot(entries)
        self.assertEqual((state['carrying_confirmed'], state['carrying']), (False, None))
        self.assertTrue(stock['SHELF_MILK', 0]['occupied'])
        self.assertTrue(self.twin.confirmed_task(ROBOT, task_result()))
        state, stock = snapshot(self.twin.events_since()[1])
        self.assertEqual((state['carrying_confirmed'], state['carrying']), (True, 'Milk'))
        self.assertFalse(stock['SHELF_MILK', 0]['occupied'])
        self.assertFalse(self.twin.confirmed_task(ROBOT, task_result()))
        self.twin.inventory_snapshot([dict(slot_id=5, state='empty', product_type=None)])
        updates = self.twin.events_since(revision)[1]
        self.assertEqual([m['type'] for m in updates], ['robot.action', 'robot.state', 'shelf.inventory'])
        self.assertTrue(updates[1]['data']['carrying_confirmed'])
        self.twin.robot_state(ROBOT, dict(self.report, order_id='delivery', status='MOVING'))
        self.assertTrue(snapshot(self.twin.events_since()[1])[0]['carrying_confirmed'])
        self.twin.robot_state(ROBOT, dict(self.report, order_id='delivery', carrying=None))
        self.assertFalse(snapshot(self.twin.events_since()[1])[0]['carrying_confirmed'])

    def test_stale_or_offline_never_replays_grab_or_reconfirms_on_old_report(self):
        for status in ('offline', 'stale', 'error'):
            with self.subTest(status=status):
                twin = LiveTwin({ROBOT: 'AGV_02'}, clock=lambda: self.now)
                twin.robot_state(ROBOT, self.report)
                self.now += TTL / 2
                twin.confirmed_task(ROBOT, task_result())
                if status == 'stale':
                    self.now += TTL / 2 + .01
                else:
                    twin.invalidate_robot(ROBOT, status=status)
                state, _ = snapshot(twin.events_since()[1])
                self.assertEqual(state['status'], status)
                self.assertFalse(state['position_valid'])
                self.assertFalse(state['carrying_confirmed'])
                self.assertNotIn('carrying', state)
                self.assertEqual(snapshot(twin.events_since(0)[1])[0], state)
                twin.robot_state(ROBOT, self.report)
                self.assertFalse(twin.confirmed_task(ROBOT, task_result()))
                self.assertFalse(snapshot(twin.events_since()[1])[0]['carrying_confirmed'])

    def test_unverified_different_order_or_session_cannot_create_cargo(self):
        self.twin.robot_state(ROBOT, self.report)
        for index, change in enumerate((dict(result='failed'), dict(robot_session='old'), dict(order_id='old'))):
            result = dict(task_result(), event_id='other-%s' % index, **change)
            self.assertFalse(self.twin.confirmed_task(ROBOT, result))
        self.assertFalse(snapshot(self.twin.events_since(0)[1])[0]['carrying_confirmed'])
        self.assertTrue(self.twin.confirmed_task(ROBOT, task_result()))
        self.twin.robot_state(ROBOT, dict(self.report, robot_session='new'))
        self.assertFalse(snapshot(self.twin.events_since()[1])[0]['carrying_confirmed'])

    def test_two_vehicles_and_late_conflicting_result_stay_isolated(self):
        twin = LiveTwin({'physical-1': 'AGV_01', ROBOT: 'AGV_02'}, clock=lambda: self.now)
        twin.robot_state('physical-1', self.report)
        twin.robot_state(ROBOT, self.report)
        twin.confirmed_task(ROBOT, task_result())
        revision, messages = twin.events_since()
        self.assertEqual([(m['data']['agv_id'], m['data']['carrying']) for m in messages
                          if m['type'] == 'robot.state'], [('AGV_01', None), ('AGV_02', 'Milk')])
        with self.assertRaises(ValueError):
            twin.confirmed_task(ROBOT, dict(task_result(), item='juice', carrying='juice'))
        self.assertEqual(twin.events_since(revision), (revision, []))
        twin.invalidate_robot('physical-1', status='offline')
        self.assertFalse(twin.confirmed_task('physical-1', task_result()))
        self.assertEqual([m['data']['carrying'] for m in twin.events_since()[1]
                          if m['type'] == 'robot.state' and m['data']['carrying_confirmed']], ['Milk'])


if __name__ == '__main__':
    unittest.main()
