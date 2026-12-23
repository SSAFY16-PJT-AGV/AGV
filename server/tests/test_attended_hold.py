"""Supervised shelf-order holds using only synthetic navigation and MQTT callbacks."""
from contextlib import contextmanager, nullcontext
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException, Request

from agv.link import FakeLink
from agv.link.attended import AttendedController
from agv.link.mqtt import MqttLink
from agv.nav import NavMap, Navigator
from agv.tests import test_task
from agv.tests.test_link_disconnect_fence import Runner
from server import manual_transfer
from server.live_mqtt import LiveMqtt, LivePublishError
from server.tests import test_transfer_pipeline as pipeline
from server.tests.test_live_mqtt import FakeClient, field_order, packet
from server.tests.test_live_runtime import MAP


ROBOT = 'physical-2'


def identity(session, order):
    return dict(robot_session=session, map_id=order['map_id'], order_id=order['order_id'], seq=order['seq'])


class AttendedHoldTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.pending = []
        self.link = FakeLink(ROBOT)
        self.link.enable_route_hold = Mock()
        self.link.poll_route_holds = self.poll
        self.link.hold_ready = True
        self.nav = Navigator(NavMap(MAP), start='N02', hold_at_end=True)
        self.tasks, _ = test_task.TestExecutor().make(['milk', 'empty', 'empty', 'empty'])
        self.tasks.arm.cancel_pending = Mock()
        self.ctl = AttendedController(self.link, self.nav, MAP, start_node='N02', tasks=self.tasks)
        self.runner = Runner()
        self.runner._sent = (0., 0.)
        self.ctl.attach(self.runner)
        self.order = field_order()
        self.hold = identity(self.ctl.session, self.order)

    def poll(self):
        requests, self.pending = self.pending, []
        return requests

    def start(self):
        self.link.send(self.order)
        self.assertEqual(self.ctl.step(1.)['status'], 'MOVING')
        self.assertEqual(self.runner.resume_count, 1)
        self.assertIsNone(self.ctl.rejected)

    def arrive(self):
        self.nav.resumed()
        self.nav.on_patch('blue', 0)
        self.nav.on_tee_early(0, self.nav.spur['side'])
        self.runner.hold(self.nav.spur_arrived()['reason'])

    def test_no_start_without_hold_subscription(self):
        self.link.enable_route_hold.assert_called_once_with()
        self.link.hold_ready = False
        self.link.send(self.order)
        state = self.ctl.step(1.)
        self.assertFalse(state['hold_ready'])
        self.assertEqual(state['rejected']['order_id'], self.order['order_id'])
        self.assertIsNone(self.ctl.book.current)
        self.assertEqual(self.runner.resume_count, 0)

    def test_hold_queued_before_first_order_latches_and_reports_after_zero(self):
        self.pending.extend([self.hold, self.hold])
        self.ctl.step(.5)
        self.link.send(self.order)
        self.ctl.step(1.)
        self.assertIsNone(self.ctl.book.current)
        self.assertEqual(self.link.states[-1]['status'], 'ERROR')
        self.assertEqual(self.link.states[-1]['rejected']['order_id'], self.order['order_id'])
        self.link.send(dict(self.order, order_id='next'))
        self.ctl.step(2.)
        self.assertEqual(self.runner.resume_count, 0)
        self.assertFalse(self.link.events or self.link.tasks)

    def test_other_session_map_order_sequence_and_replayed_order_do_not_stop_or_resume(self):
        self.pending.extend(dict(self.hold, **change) for change in
                            (dict(robot_session='old'), dict(map_id='old'), dict(order_id='other'), dict(seq=2)))
        self.start()
        self.link.send(self.order)
        self.assertEqual(self.ctl.step(2.)['status'], 'MOVING')
        self.assertFalse(self.ctl._route_hold)
        self.assertEqual(self.runner.resume_count, 1)

    def test_hold_during_motion_waits_for_zero_before_reporting_and_blocks_restart(self):
        self.start()
        self.runner._sent = (.2, .2)
        self.pending.extend([self.hold, self.hold])
        self.ctl.step(2.)
        self.assertEqual(self.runner.state, 'hold')
        self.assertIsNone(self.ctl.error)
        self.assertEqual(self.link.states[-1]['status'], 'MOVING')
        self.runner._sent = (0., 0.)
        self.assertEqual(self.ctl.step(3.)['status'], 'ERROR')
        self.assertEqual(self.link.states[-1]['status'], 'ERROR')
        self.link.send(self.order)
        self.ctl.step(4.)
        self.assertEqual(self.runner.resume_count, 1)
        self.assertFalse(self.link.events or self.link.tasks or self.ctl.book.finished)

    def test_hold_before_arrival_evidence_prevents_arm_start(self):
        self.start()
        self.arrive()
        self.pending.append(self.hold)
        with patch.object(self.tasks, 'start') as begin:
            self.assertEqual(self.ctl.step(2.)['status'], 'ERROR')
            begin.assert_not_called()
        self.assertFalse(self.link.events or self.link.tasks)

    def interrupt_task(self):
        with patch.object(self.tasks, 'step') as advance:
            for now in (3., 4.):
                self.assertEqual(self.ctl.step(now)['status'], 'ERROR')
            advance.assert_not_called()
        self.tasks.arm.cancel_pending.assert_called_once_with()
        self.assertFalse(self.link.shelves or self.link.tasks or self.ctl.book.finished)

    def test_hold_during_shelf_task_cannot_advance_or_report_completion(self):
        self.start()
        self.arrive()
        self.assertEqual(self.ctl.step(2.)['status'], 'WORKING')
        self.pending.append(self.hold)
        self.interrupt_task()

    def test_disconnect_during_shelf_task_cannot_advance_after_reconnect(self):
        self.start()
        self.arrive()
        self.assertEqual(self.ctl.step(2.)['status'], 'WORKING')
        self.link.connected, self.link.disconnected_at = False, 2.9
        self.interrupt_task()
        self.link.connected = True
        self.assertEqual(self.ctl.step(5.)['status'], 'ERROR')
        self.assertFalse(self.link.tasks)

    def test_disconnect_callback_begins_before_connected_flag_changes(self):
        self.start()
        self.arrive()
        self.assertEqual(self.ctl.step(2.)['status'], 'WORKING')
        self.link.disconnect_pending = lambda: True
        self.assertTrue(self.link.connected)
        self.interrupt_task()

    def test_turn_rejecting_hold_must_not_be_reported_as_stopped(self):
        self.start()
        self.runner.state = 'pivot'
        self.runner._sent = (-.2, .2)
        self.pending.append(self.hold)
        with patch.object(self.runner, 'hold', return_value=False) as hold:
            for now in (2., 3.):
                self.assertEqual(self.ctl.step(now)['status'], 'MOVING')
            self.assertEqual(hold.call_count, 2)
        self.assertFalse(self.link.events or self.link.tasks)
        self.runner.state = 'follow'
        self.ctl.step(4.)
        self.assertEqual(self.runner.state, 'hold')
        self.runner._sent = (0., 0.)
        self.assertEqual(self.ctl.step(5.)['status'], 'ERROR')

    def callback_link(self):
        with patch('agv.link.mqtt.mqtt', Mock()), patch.dict(os.environ, {}, clear=True):
            link = MqttLink(ROBOT)
        link.c.subscribe.side_effect = [(0, 11), (0, 12)]
        ctl = AttendedController(link, self.nav, MAP, start_node='N02', tasks=self.tasks)
        ctl.attach(self.runner)
        link._on_connect(link.c, None, {}, 0)
        link._on_subscribe(link.c, None, 11, [1])
        self.assertFalse(ctl.state()['hold_ready'])
        link._on_subscribe(link.c, None, 12, [1])
        self.assertTrue(ctl.state()['hold_ready'])
        return link, ctl

    def test_broker_callbacks_order_and_hold_same_cycle_do_not_resume(self):
        link, ctl = self.callback_link()
        msg = identity(ctl.session, self.order)
        link._on_message(link.c, None, packet(link.topic('order'), self.order))
        for kwargs in (dict(qos=0), dict(retain=True)):
            link._on_message(link.c, None, packet(link.topic('hold'), msg, **kwargs))
        self.assertFalse(link.poll_route_holds())
        for _ in range(70):
            link._on_message(link.c, None, packet(link.topic('hold'), msg))
        self.assertFalse(link.hold_overflow)
        self.assertEqual(ctl.step(1.)['status'], 'ERROR')
        self.assertEqual(self.runner.resume_count, 0)
        self.assertIsNone(ctl.book.current)

    def test_overflow_in_callback_blocks_the_order_even_if_its_hold_cannot_be_queued(self):
        link, ctl = self.callback_link()
        self.runner.stop = Mock()
        msg = identity(ctl.session, self.order)
        for index in range(64):
            link._on_message(link.c, None, packet(link.topic('hold'), dict(msg, order_id='other-%s' % index)))
        link._on_message(link.c, None, packet(link.topic('hold'), msg))
        link._on_message(link.c, None, packet(link.topic('order'), self.order))
        self.assertTrue(link.hold_overflow)
        self.assertEqual(ctl.step(1.)['error'], 'hold_overflow')
        self.runner.stop.assert_called_once_with('hold_overflow')
        self.assertEqual(self.runner.resume_count, 0)


class HoldPublicationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.clients = []
        self.ack, self.during_publish = True, None

        def factory(purpose):
            client = FakeClient(purpose, ack=self.ack, during_publish=self.during_publish)
            self.clients.append(client)
            return client

        self.mqtt = LiveMqtt('localhost', 1883, {ROBOT}, {'N02': 'camera-02'}, enabled=True,
                             security=(None, None, None), client_factory=factory,
                             on_message=lambda *_: None, on_disconnect=lambda *_: None)
        self.addCleanup(self.mqtt.stop)
        self.mqtt.start()
        self.clients[0].grant()
        self.command = identity('session-2', field_order())
        self.kw = dict(expected_generation=self.mqtt.generation, can_publish=lambda: True,
                       publish_guard=nullcontext)

    def test_order_then_same_id_hold_are_distinct_single_attempt_qos1_messages(self):
        self.mqtt.publish_order(ROBOT, field_order(), **self.kw)
        events = []

        @contextmanager
        def guard():
            events.append('lock')
            yield
            self.assertTrue(self.clients[-1].sent)
            events.append('unlock')

        self.during_publish = lambda: events.append('PUBACK')
        self.kw.update(can_publish=lambda: events.append('checked') or True, publish_guard=guard)
        receipt = self.mqtt.publish_hold(ROBOT, self.command, **self.kw)
        self.assertEqual(events, ['lock', 'checked', 'unlock', 'PUBACK'])
        self.assertEqual(receipt, dict(broker_acked=True, generation=self.mqtt.generation))
        self.assertEqual(self.clients[-1].sent, [('agv/physical-2/hold', self.command, 1, False)])
        self.assertTrue(self.clients[-1].stopped)
        self.assertFalse(self.clients[-1]._reconnect_on_failure)
        with self.assertRaises(LivePublishError):
            self.mqtt.publish_hold(ROBOT, self.command, **self.kw)
        self.assertEqual(len(self.clients), 3)

    def test_hold_rejects_invalid_identity_or_unregistered_vehicle_before_connect(self):
        for change in (dict(seq=True), dict(seq=0), dict(seq=2), dict(robot_session=''),
                       dict(map_id=' '), dict(order_id=''), dict(resume=True)):
            with self.assertRaises(ValueError):
                self.mqtt.publish_hold(ROBOT, dict(self.command, **change), **self.kw)
        with self.assertRaises(ValueError):
            self.mqtt.publish_hold('physical-1', self.command, **self.kw)
        self.assertEqual(len(self.clients), 1)

    def test_generation_or_authorization_change_fences_enqueue(self):
        with self.assertRaises(LivePublishError):
            self.mqtt.publish_hold(ROBOT, self.command, **dict(self.kw, expected_generation=-1))
        self.assertEqual(len(self.clients), 1)
        for index, gate in enumerate((lambda: False, lambda: self.clients[0].disconnect() or True)):
            with self.assertRaises(LivePublishError):
                self.mqtt.publish_hold(ROBOT, dict(self.command, order_id=str(index)),
                                       **dict(self.kw, can_publish=gate))
            self.assertFalse(self.clients[-1].sent)

    def test_missing_puback_does_not_automatically_publish_again(self):
        self.ack = False
        for _ in range(2):
            with self.assertRaises(LivePublishError):
                self.mqtt.publish_hold(ROBOT, self.command, **self.kw)
        self.assertEqual(len(self.clients), 2)
        self.assertEqual(len(self.clients[-1].sent), 1)

    def test_operator_hold_with_unreal_disconnected_blocks_route_before_publish(self):
        transfer = pipeline.TransferPipeline()
        self.addCleanup(transfer.doCleanups)
        transfer.setUp()
        live = transfer.live
        job = manual_transfer.submit(live, 1, 7)
        _, order = live.mqtt.orders[0]
        live.mqtt.publish_hold = self.mqtt.publish_hold
        app = SimpleNamespace(state=SimpleNamespace(live_runtime=live, transfer_secret='a'*40, twin_peers=set()))
        request = Request(dict(type='http', scheme='http', method='POST', path='/control/transfer/hold',
                               app=app, client=('127.0.0.1', 12345), headers=[
                                   (b'host', b'127.0.0.1:8790'), (b'origin', b'http://127.0.0.1:8790'),
                                   (b'content-type', b'application/json'), (b'x-field-session', b'a'*40)]))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('AGV_OBSERVATION_API_TOKEN', None)
        body = manual_transfer.Hold(robot=ROBOT, order_id=order['order_id'])
        with self.assertRaises(HTTPException):
            manual_transfer.hold(request, body.model_copy(update=dict(robot='physical-1')))
        response = json.loads(manual_transfer.hold(request, body).body)
        self.assertEqual(self.clients[-1].sent, [('agv/physical-2/hold', identity(transfer.ctl.session, order), 1, False)])
        self.assertEqual(live.routes.leg(body.order_id)['state'], 'blocked')
        self.assertEqual(live.inventory.get_job(job['job_id'])['state'], 'unknown')
        self.assertFalse(response['enabled'])
        with self.assertRaises(HTTPException):
            manual_transfer.hold(request, body)
        self.assertEqual(len(self.clients), 2)


if __name__ == '__main__':
    unittest.main()
