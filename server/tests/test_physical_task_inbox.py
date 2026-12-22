import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from agv.link.task_msgs import encode_result, encode_shelf
from agv.task.model import ShelfView, SlotView, Task, TaskOutcome
from server.mqtt_client import MqttService
from server.physical_task_inbox import PhysicalTaskInbox, MAP


def reports(order='pick-1', action='load', shelf='N01', item='milk', session='s1'):
    base = (int(shelf[1:]) - 1) * 4
    ctx = dict(session=session, event_id=order + '-a', ts=1.5, order_id=order,
               map_id=MAP, slot_ids=list(range(base + 1, base + 5)))
    state = 'empty' if action == 'load' else item
    view = ShelfView(shelf, True, {k: SlotView(k, state if k == 1 else 'unknown', None, None, None)
                                   for k in range(1, 5)}, None, None)
    outcome = TaskOutcome(Task(action, shelf, 1, item), True, None,
                          item if action == 'load' else None, None, view)
    return encode_result(outcome, ctx), encode_shelf(view, 'after', dict(ctx, event_id=order + '-b'))


def send(inbox, event, retained=False):
    topic = 'task' if event['type'] == 'task_result' else 'shelf'
    return inbox.ingest('agv/physical-1/' + topic, json.dumps(event).encode(),
                        retained=retained, received_at=3)


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.box = PhysicalTaskInbox(':memory:')
        self.addCleanup(self.box.close)
        self.box.bind('physical-1', 's1', 'pick-1')
        self.task, self.after = reports()

    def test_duplicate_and_conflicting_event(self):
        self.assertEqual('accepted', send(self.box, self.task))
        self.assertEqual('duplicate', send(self.box, dict(reversed(list(self.task.items())))))
        self.assertEqual('conflict', send(self.box, dict(self.task, result='failed')))
        send(self.box, self.after)
        self.assertIsNone(self.box.pair('physical-1', 's1', 'pick-1'))

    def test_old_session_and_retained(self):
        self.assertEqual('rejected', send(self.box, self.task, True))
        for key in ('robot_session', 'map_id', 'order_id'):
            self.assertEqual('rejected', send(self.box, dict(self.task, **{key: 'other'})))

    def test_after_missing_never_commits(self):
        send(self.box, self.task)
        send(self.box, dict(self.after, phase='before', event_id='before'))
        self.assertIsNone(self.box.pair('physical-1', 's1', 'pick-1'))

    def test_conflict_taints_both_orders(self):
        send(self.box, self.task)
        self.box.bind('physical-1', 's1', 'next')
        task, after = reports('next')
        self.assertEqual('conflict', send(self.box, dict(task, event_id=self.task['event_id'])))
        send(self.box, task)
        send(self.box, after)
        self.assertIsNone(self.box.pair('physical-1', 's1', 'next'))

    def test_live_loss_or_changed_session_invalidates_binding(self):
        client = Mock()
        client.subscribe.return_value = (0, 7)
        service = MqttService('unused', 1883, client=client, inbox=self.box)
        service._on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
        for suffix, payload in [('conn', b'offline'), ('state', b'{"robot_session":"s2"}')]:
            self.box.bind('physical-1', 's1', 'pick-1')
            service._on_message(client, None, SimpleNamespace(topic='agv/physical-1/' + suffix,
                                                              payload=payload, retain=False))
            self.assertEqual('rejected', send(self.box, self.task))

    def test_reverse_order_and_mqtt_subscription(self):
        client = Mock()
        client.subscribe.return_value = (0, 7)
        service = MqttService('unused', 1883, client=client, inbox=self.box)
        service._on_connect(client, None, None, SimpleNamespace(is_failure=False), None)
        self.assertIn(('agv/physical-1/shelf', 1), client.subscribe.call_args.args[0])
        for kind, event in [('shelf', self.after), ('task', self.task)]:
            service._on_message(client, None, SimpleNamespace(topic='agv/physical-1/' + kind,
                                payload=json.dumps(event).encode(), retain=False))
        self.assertEqual((self.task, self.after), self.box.pair('physical-1', 's1', 'pick-1'))
        client.publish.assert_not_called()
        service._on_disconnect(client, None, None, None, None)
        self.assertIsNone(self.box.pair('physical-1', 's1', 'pick-1'))
