import json
from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from server.live_mqtt import LiveMqtt, LivePublishError
from server.live_twin import LiveTwin, LiveTwinGap


def reason(value=0):
    return SimpleNamespace(is_failure=value >= 128, value=value)


def packet(topic, payload, qos=1, retain=False, mid=5):
    encoded = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return SimpleNamespace(topic=topic, payload=encoded, qos=qos, retain=retain, mid=mid)


class FakeClient:
    def __init__(self, purpose, *, ack=True, during_publish=None):
        self.purpose = purpose
        self._reconnect_on_failure = purpose == 'receiver'
        self.connected = False
        self.puback = ack
        self.during_publish = during_publish
        self.subscriptions = []
        self.sent = []
        self.acks = []
        self.stopped = False

    def connect(self, host, port, keepalive):
        self.connected = True
        return 0

    def loop_start(self):
        self.on_connect(self, None, None, reason(), None)
        return 0

    def loop_stop(self):
        self.stopped = True
        return 0

    def subscribe(self, subscriptions):
        self.subscriptions = subscriptions
        return 0, 32

    def grant(self):
        self.on_subscribe(self, None, 32, [reason(qos) for _topic, qos in self.subscriptions], None)

    def is_connected(self):
        return self.connected

    def disconnect(self):
        self.connected = False
        self.on_disconnect(self, None, None, reason(), None)
        return 0

    def ack(self, mid, qos):
        self.acks.append((mid, qos))
        return 0

    def publish(self, topic, payload, qos, retain):
        self.sent.append((topic, json.loads(payload), qos, retain))
        return SimpleNamespace(rc=0, wait_for_publish=lambda **_kwargs: (
            self.during_publish() if self.during_publish else None), is_published=lambda: self.puback)


def camera_frame():
    return dict(camera_id='camera-02', capture_id='1', captured_at=1700000000., shelf_id='N02',
                slots=[dict(slot_id=5, state='occupied', product_type='milk', marker_id=30),
                       *[dict(slot_id=i, state='unknown', product_type=None, marker_id=None) for i in (6, 7, 8)]])


def field_order():
    return dict(order_id='T1', seq=1, map_id='mat_ssafy_v3@v0', nodes=['N02', 'D02'],
                released_until='D02', action_at_end={'type': 'pick', 'slot_id': 5, 'product_type': 'milk'})


def robot_state():
    return dict(ts=2., map_id='mat_ssafy_v3@v0', robot_session='session-1', last_node='D02',
                edge=None, next_node=None, progress=None, pose=dict(x=343., y=1016., th=None),
                status='WORKING', battery=None, carrying=None, task={'phase': 'look_before'},
                order_id='T1', seq=1, released_until='D02', error=None, rejected=None,
                task_capabilities={'observe': True, 'pick_place': True})


def task_result():
    return dict(type='task_result', order_id='T1', robot_session='session-1', event_id='event-1',
                map_id='mat_ssafy_v3@v0', ts=3., action='load', shelf='N02', slot=1, slot_id=5, item='milk',
                result='done', carrying='milk', reason=None, shelf_state=dict(shelf='N02', seen=True,
                    slots=[dict(slot=i - 4, slot_id=i, state='empty', product_type=None) for i in (5, 6, 7, 8)],
                    wrong_shelf=None))


class LiveMqttTest(unittest.TestCase):
    def setUp(self):
        self.clients = []
        self.received = []
        self.lost = []
        self.ack = True
        self.during_publish = None

        def factory(purpose):
            client = FakeClient(purpose, ack=self.ack, during_publish=self.during_publish)
            self.clients.append(client)
            return client

        self.service = LiveMqtt('127.0.0.1', 1883, {'physical-1'}, {'N02': 'camera-02'},
                                enabled=True, security=(None, None, None), client_factory=factory,
                                on_message=lambda *args: self.received.append(args), on_disconnect=self.lost.append)
        self.service.start()
        self.receiver = self.clients[0]

    def tearDown(self):
        self.service.stop()

    def deliver(self, message):
        self.receiver.on_message(self.receiver, None, message)

    def test_allowlisted_subscriptions_and_suback_gate(self):
        self.assertEqual(dict(self.receiver.subscriptions), {
            'agv/physical-1/conn': 1, 'agv/physical-1/state': 0, 'agv/physical-1/event': 1,
            'agv/physical-1/task': 1, 'agv/physical-1/shelf': 1, 'vision/shelf/N02': 1})
        self.deliver(packet('vision/shelf/N02', camera_frame()))
        self.deliver(packet('agv/physical-1/task', task_result()))
        self.assertFalse(self.received)
        self.assertFalse(self.receiver.acks)
        self.receiver.grant()
        self.assertTrue(self.service.ready)
        self.deliver(packet('vision/shelf/N02', camera_frame()))
        self.assertEqual(self.received[0], ('vision', 'N02', camera_frame(), self.service.generation))
        self.assertEqual(self.receiver.acks[-1], (5, 1))

    def test_observation_only_receiver_drops_and_acknowledges_pre_ready_camera_frames(self):
        receiver = FakeClient('receiver')
        reports = []
        service = LiveMqtt('127.0.0.1', 1883, {}, {'N02': 'camera-02'}, enabled=True,
                           security=(None, None, None), client_factory=lambda _: receiver,
                           on_message=lambda *args: reports.append(args), on_disconnect=lambda _: None)
        self.addCleanup(service.stop)
        service.start()
        receiver.on_message(receiver, None, packet('vision/shelf/N02', camera_frame(), mid=4))
        receiver.on_message(receiver, None, packet('agv/physical-1/task', task_result(), mid=5))
        self.assertFalse(reports)
        self.assertEqual(receiver.acks, [(4, 1)])
        receiver.grant()
        receiver.on_message(receiver, None, packet('vision/shelf/N02', camera_frame(), mid=6))
        self.assertEqual(reports, [('vision', 'N02', camera_frame(), service.generation)])
        self.assertEqual(receiver.acks, [(4, 1), (6, 1)])

    def test_existing_robot_retained_connection_is_delivered_after_suback_only(self):
        self.deliver(packet('agv/physical-1/conn', b'online', retain=True, mid=7))
        self.deliver(packet('agv/physical-1/state', robot_state(), qos=0, retain=True))
        self.assertFalse(self.received)
        self.receiver.grant()
        self.assertEqual(self.received, [('conn', 'physical-1', 'online', self.service.generation)])
        self.assertIn((7, 1), self.receiver.acks)
        self.deliver(packet('agv/physical-1/conn', b'offline', retain=True, mid=8))
        self.assertEqual(self.received[-1], ('conn', 'physical-1', 'offline', self.service.generation))
        self.deliver(packet('agv/physical-1/task', task_result(), retain=True))
        self.assertEqual(len(self.received), 2)

    def test_early_connection_is_discarded_when_subscription_is_rejected(self):
        self.deliver(packet('agv/physical-1/conn', b'online', retain=True))
        grants = [reason(qos) for _topic, qos in self.receiver.subscriptions]
        grants[0] = reason(128)
        self.receiver.on_subscribe(self.receiver, None, 32, grants, None)
        self.receiver.connected = True
        self.receiver.on_connect(self.receiver, None, None, reason(), None)
        self.receiver.grant()
        self.assertFalse(self.received)

    def test_rejected_suback_retries_without_using_partial_reports(self):
        with patch('server.subscription_retry.threading.Timer') as timer, \
                patch.object(self.receiver, 'subscribe', return_value=(0, 33)) as subscribe:
            grants = [reason(qos) for _topic, qos in self.receiver.subscriptions]
            rejected = list(grants)
            rejected[0] = reason(128)
            self.deliver(packet('agv/physical-1/conn', b'online', retain=True))
            self.receiver.on_subscribe(self.receiver, None, 32, rejected, None)
            self.assertFalse(self.service.ready)
            delay, retry = timer.call_args.args
            self.assertEqual(delay, 1)
            self.assertTrue(self.receiver.connected)
            self.deliver(packet('agv/physical-1/conn', b'offline', retain=True))
            retry()
            subscribe.assert_called_once_with(self.receiver.subscriptions)
            self.receiver.on_subscribe(self.receiver, None, 32, grants, None)
            self.assertFalse(self.service.ready)
            self.receiver.on_subscribe(self.receiver, None, 33, grants, None)
            self.assertTrue(self.service.ready)
            self.assertFalse(self.received)
            self.deliver(packet('agv/physical-1/conn', b'online'))
            self.assertEqual(self.received, [('conn', 'physical-1', 'online', self.service.generation)])

    def test_incomplete_suback_retry_is_cancelled_on_stop(self):
        with patch('server.subscription_retry.threading.Timer') as timer, \
                patch.object(self.receiver, 'subscribe') as subscribe:
            self.receiver.on_subscribe(self.receiver, None, 32, [], None)
            self.assertFalse(self.service.ready)
            delay, retry = timer.call_args.args
            self.assertEqual(delay, 1)
            self.service.stop()
            timer.return_value.cancel.assert_called_once()
            retry()
            subscribe.assert_not_called()

    def test_invalid_live_allowed_packet_revokes_previous_evidence(self):
        invalid = []
        self.service._on_invalid = lambda *args: invalid.append(args)
        self.receiver.grant()
        self.deliver(packet('vision/shelf/N02', b'invalid-json'))
        self.deliver(packet('agv/physical-1/state', b'invalid-json', qos=0))
        self.deliver(packet('vision/shelf/N02', b'invalid-json', retain=True))
        self.deliver(packet('vision/shelf/N01', b'invalid-json'))
        self.assertEqual(invalid, [('vision', 'N02', self.service.generation),
                                   ('state', 'physical-1', self.service.generation)])
        self.assertFalse(self.received)

    def test_missing_physical_idle_fields_cannot_be_accepted_as_empty_robot(self):
        invalid = []
        self.service._on_invalid = lambda *args: invalid.append(args)
        self.receiver.grant()
        incomplete = robot_state()
        incomplete.pop('carrying')
        self.deliver(packet('agv/physical-1/state', incomplete, qos=0))
        bad_seq = dict(robot_state(), seq=True)
        self.deliver(packet('agv/physical-1/state', bad_seq, qos=0))
        self.assertFalse(self.received)
        self.assertEqual(invalid, [('state', 'physical-1', self.service.generation)] * 2)

    def test_rejects_malformed_retained_forged_and_downgraded_messages(self):
        self.receiver.grant()
        self.deliver(packet('vision/shelf/N02', camera_frame(), retain=True))
        self.deliver(packet('vision/shelf/N02', camera_frame(), qos=0))
        self.deliver(packet('vision/shelf/N02', dict(camera_frame(), camera_id='forged')))
        self.deliver(packet('vision/shelf/N01', camera_frame()))
        self.deliver(packet('agv/physical-2/state', robot_state(), qos=0))
        self.deliver(packet('agv/physical-1/state', b'{"ts":1,"ts":2}', qos=0))
        self.assertFalse(self.received)
        self.deliver(packet('agv/physical-1/state', robot_state(), qos=0))
        self.deliver(packet('agv/physical-1/conn', b'online'))
        self.deliver(packet('agv/physical-1/task', task_result()))
        self.assertEqual([row[0] for row in self.received], ['state', 'conn', 'task'])

    def test_suback_downgrade_stays_unready_and_failed_durable_callback_disconnects(self):
        requested = [reason(qos) for _topic, qos in self.receiver.subscriptions]
        requested[0] = reason(0) if requested[0].value == 1 else reason(128)
        self.receiver.on_subscribe(self.receiver, None, 32, requested, None)
        self.assertFalse(self.service.ready)
        self.assertTrue(self.receiver.connected)
        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', field_order())
        self.receiver.on_connect(self.receiver, None, None, reason(), None)
        self.receiver.grant()

        def fail(*_args):
            raise RuntimeError('durable callback failed')

        self.service._on_packet = fail
        self.deliver(packet('vision/shelf/N02', camera_frame()))
        self.assertFalse(self.service.ready)
        self.assertFalse(self.receiver.connected)
        self.assertFalse(self.receiver.acks)

    def test_remote_live_broker_requires_authenticated_tls(self):
        with self.assertRaisesRegex(ValueError, 'requires MQTT_USERNAME and MQTT_TLS_CA'):
            LiveMqtt('192.0.2.1', 1883, {'physical-1'}, {'N02': 'camera-02'}, enabled=True,
                     security=(None, None, None), on_message=lambda *_: None, on_disconnect=lambda *_: None)

    def test_disconnect_changes_generation_and_fences_old_attempt(self):
        self.receiver.grant()
        generation = self.service.generation
        self.receiver.disconnect()
        self.assertFalse(self.service.ready)
        self.assertEqual(self.lost, [generation + 1])
        self.receiver.connected = True
        self.receiver.on_connect(self.receiver, None, None, reason(), None)
        self.receiver.grant()
        self.assertGreater(self.service.generation, generation)
        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', field_order(), expected_generation=generation)

    def test_field_order_published_once_with_fresh_non_reconnecting_client(self):
        self.receiver.grant()
        receipt = self.service.publish_order('physical-1', field_order(), expected_generation=self.service.generation)
        publisher = self.clients[1]
        self.assertEqual(publisher.sent, [('agv/physical-1/order', field_order(), 1, False)])
        self.assertTrue(receipt['broker_acked'])
        self.assertFalse(publisher._reconnect_on_failure)
        self.assertTrue(publisher.stopped)
        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', field_order())
        with self.assertRaises(ValueError):
            self.service.publish_order('physical-2', field_order())
        with self.assertRaises(ValueError):
            self.service.publish_order('physical-1', dict(field_order(), seq=0))

    def test_puback_or_generation_uncertainty_cannot_be_retried(self):
        self.receiver.grant()
        self.ack = False
        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', field_order())
        self.assertTrue(self.clients[-1].stopped)
        self.ack = True
        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', field_order())
        self.during_publish = self.receiver.disconnect
        second = dict(field_order(), order_id='T2')
        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', second)
        self.assertFalse(self.service.ready)

    def test_live_publication_guard_runs_after_connect_before_enqueue(self):
        self.receiver.grant()
        checks = []

        def revoked():
            checks.append((self.clients[-1].connected, self.service.ready))
            return False

        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', field_order(), can_publish=revoked)
        self.assertEqual(checks, [(True, True)])
        self.assertEqual(self.clients[-1].sent, [])
        second = dict(field_order(), order_id='T2')

        def generation_changes():
            self.receiver.disconnect()
            return True

        with self.assertRaises(LivePublishError):
            self.service.publish_order('physical-1', second, can_publish=generation_changes)
        self.assertEqual(self.clients[-1].sent, [])

    def test_publication_guard_holds_through_enqueue_not_puback(self):
        self.receiver.grant()
        events = []
        original = FakeClient.publish

        @contextmanager
        def guard():
            events.append('enter')
            try:
                yield
            finally:
                events.append('exit')

        def can_publish():
            events.append('check')
            return True

        def enqueue(client, *args, **kwargs):
            events.append('enqueue')
            return original(client, *args, **kwargs)

        self.during_publish = lambda: events.append('PUBACK')
        with patch.object(FakeClient, 'publish', enqueue):
            self.service.publish_order('physical-1', field_order(), can_publish=can_publish,
                                       publish_guard=guard)
        self.assertEqual(events, ['enter', 'check', 'enqueue', 'exit', 'PUBACK'])


class LiveTwinTest(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.twin = LiveTwin({'physical-1': 'AGV_01'}, clock=lambda: self.now, history_size=4)

    def test_working_robot_null_battery_and_freshness(self):
        self.assertTrue(self.twin.robot_state('physical-1', robot_state()))
        revision, messages = self.twin.events_since()
        data = messages[0]['data']
        self.assertEqual((data['agv_id'], data['current_node'], data['status']), ('AGV_01', 'D02', 'working'))
        self.assertEqual((data['x'], data['y']), (.343, 1.016))
        self.assertIsNone(data['battery'])
        self.assertFalse(data['battery_known'])
        self.assertTrue(data['position_valid'])
        self.now += 2
        stale_revision, messages = self.twin.events_since()
        self.assertEqual(stale_revision, revision + 1)
        unavailable = messages[0]['data']
        self.assertEqual(unavailable['status'], 'stale')
        self.assertFalse(unavailable['position_valid'])
        self.assertEqual(unavailable['current_node'], '')
        self.assertTrue({'x', 'y', 'yaw', 'carrying'}.isdisjoint(unavailable))
        self.assertEqual(self.twin.events_since(0), (stale_revision, messages))
        self.assertEqual(self.twin.events_since(stale_revision), (stale_revision, []))

    def test_disconnect_does_not_replay_old_robot_state(self):
        self.twin.robot_state('physical-1', robot_state())
        self.twin.invalidate_robot('physical-1', status='offline')
        self.twin.robot_state('physical-1', dict(robot_state(), battery=.5))
        _revision, messages = self.twin.events_since(0)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]['data']['status'], 'offline')
        self.assertFalse(messages[0]['data']['position_valid'])
        self.assertEqual(messages[1]['data']['battery'], 50.)
        self.assertTrue(messages[1]['data']['position_valid'])

    def test_error_status_has_no_stale_or_invented_position(self):
        self.twin.robot_state('physical-1', robot_state())
        errored = dict(robot_state(), status='ERROR', error='link_lost')
        self.assertFalse(self.twin.robot_state('physical-1', errored))
        revision, messages = self.twin.events_since(0)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['data']['status'], 'error')
        self.assertFalse(messages[0]['data']['position_valid'])
        self.assertIsNone(messages[0]['data']['battery'])
        self.assertFalse(self.twin.robot_state('physical-1', errored))
        self.assertEqual(self.twin.events_since(revision), (revision, []))

    def test_action_before_slot_change_and_unknown_does_not_clear(self):
        initial = dict(slot_id=5, state='occupied', product_type='milk')
        self.twin.inventory_snapshot({'slots': [initial, dict(slot_id=6, state='unknown', product_type=None)]})
        revision, messages = self.twin.events_since()
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]['data'], dict(shelf_id='SHELF_MILK', slot_index=0,
                                                  occupied=True, product_type='Milk'))
        self.assertTrue(self.twin.confirmed_task('physical-1', task_result()))
        self.assertFalse(self.twin.confirmed_task('physical-1', task_result()))
        self.twin.inventory_snapshot({'slots': [dict(initial, state='empty', product_type=None)]})
        next_revision, messages = self.twin.events_since(revision)
        self.assertEqual([message['type'] for message in messages], ['robot.action', 'shelf.inventory'])
        self.assertEqual(messages[0]['data']['action'], 'grab')
        self.assertEqual(messages[1]['data']['occupied'], False)
        self.assertEqual(self.twin.events_since()[1], [messages[1]])
        self.twin.inventory_snapshot({'slots': [dict(initial, state='unknown', product_type=None)]})
        self.assertEqual(self.twin.events_since(next_revision)[1], [])

    def test_failed_actions_are_not_projected_and_history_gap_is_reported(self):
        self.assertFalse(self.twin.confirmed_task('physical-1', dict(task_result(), result='failed')))
        for _ in range(5):
            self.twin.robot_state('physical-1', robot_state())
        with self.assertRaises(LiveTwinGap):
            self.twin.events_since(0)


if __name__ == '__main__':
    unittest.main()
