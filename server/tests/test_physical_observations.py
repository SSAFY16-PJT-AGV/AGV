"""Phase 2 is a receive-only path. No vehicle, camera, or broker is used here."""
import asyncio
import os
import unittest
from unittest.mock import patch

from server.main import app
from server.mqtt_client import MqttService
from server.physical_task_inbox import MAP, PhysicalTaskInbox
from server.tests.test_mqtt_client import FakeClient, message, reason
from server.tests.test_robot_observation_access import call, TOKEN


class PhysicalObservations(unittest.TestCase):
    def setUp(self):
        self.now = 10.
        self.client = FakeClient()
        self.box = PhysicalTaskInbox(':memory:')
        self.service = MqttService('unused', 1883, self.client, inbox=self.box, clock=lambda: self.now)
        self.addCleanup(self.service.stop)
        self.connect()
        self.state = dict(map_id=MAP, robot_session='s1', ts=10., status='WAITING',
                          last_node='D01', order_id='pick-1', seq=1, released_until='D01')
        self.event = dict(type='rear_clear', map_id=MAP, robot_session='s1', order_id='pick-1',
                          seq=1, stopped_at='D01', event_id='s1-1', cleared_resources=[['node', 'N01']])

    def connect(self, downgrade=False):
        self.client.on_connect(self.client, None, None, reason(), None)
        codes = [reason() for _ in self.client.subscriptions[-1]]
        for code, (topic, qos) in zip(codes, self.client.subscriptions[-1]):
            code.value = 0 if downgrade and topic.endswith('/event') else qos
        self.client.on_subscribe(self.client, None, 17, codes, None)

    def send(self, kind, payload, retain=False, qos=None):
        msg = message('agv/physical-1/' + kind, payload, retain)
        msg.qos = int(kind != 'state') if qos is None else qos
        self.client.on_message(self.client, None, msg)

    def obs(self):
        return self.service.physical_observations()['robots']['physical-1']

    def test_observe_subscriptions_do_not_include_orders(self):
        topics = self.client.subscriptions[-1]
        for rid in ('physical-1', 'physical-2'):
            self.assertIn(('agv/' + rid + '/event', 1), topics)
        self.assertFalse(any('/order' in topic for topic, _ in topics))

    def test_partial_qos_grant_does_not_mark_physical_observer_ready(self):
        self.connect(downgrade=True)
        self.send('state', self.state)
        self.assertFalse(self.service.physical_observations()['ready'])
        self.assertFalse(self.obs()['fresh'])

    def test_new_states_alone_cannot_revalidate_an_old_event(self):
        self.send('state', self.state)
        self.send('event', self.event)
        self.now += 3
        self.send('state', dict(self.state, ts=13))
        self.send('event', self.event)
        self.assertTrue(self.obs()['fresh'])
        self.assertEqual(self.obs()['counts']['duplicate'], 1)
        self.assertIsNone(self.obs()['event'])

    def test_new_connection_requires_a_new_live_state(self):
        self.assertIsNone(self.obs()['connection_report'])
        self.send('conn', b'online')
        self.assertEqual(self.obs()['connection_report'], 'online')
        self.send('state', self.state)
        self.send('event', self.event)
        self.send('conn', b'online')
        self.assertFalse(self.obs()['fresh'])
        self.assertFalse(self.service.snapshot()['robots']['physical-1']['state_received_live'])
        self.assertIsNone(self.obs()['event'])
        self.send('state', dict(self.state, ts=11))
        self.assertTrue(self.obs()['fresh'])

    def test_one_release_with_conflicting_event_ids_is_ambiguous(self):
        self.send('state', self.state)
        self.send('event', self.event)
        self.send('event', dict(self.event, event_id='s1-other'))
        self.assertIsNone(self.obs()['event'])
        self.assertEqual(self.obs()['counts']['conflict'], 1)

    def test_missing_or_invalid_order_does_not_replace_valid_observation(self):
        self.send('state', self.state)
        for change in (dict(robot_session=[]), dict(order_id=''), dict(seq=True),
                       dict(status=42), dict(last_node={}), dict(released_until=[])):
            self.send('state', dict(self.state, ts=12, **change))
        self.assertEqual(self.obs()['ts'], 10.)
        self.assertIsNone(self.service.physical_observations()['robots']['physical-2']['received_at'])

    def test_no_rollback_or_false_freshness(self):
        self.send('state', self.state)
        self.now += 3
        for change, retained in ((dict(ts=11), True), (dict(ts=9), False), (dict(ts=10), False),
                                 (dict(ts=11, map_id='old'), False), (dict(ts=True), False)):
            self.send('state', dict(self.state, last_node='D02', **change), retained)
        self.assertEqual(self.service.snapshot()['robots']['physical-1']['state']['last_node'], 'D01')
        self.assertFalse(self.obs()['fresh'])
        self.assertEqual(self.obs()['age_seconds'], 3)
        self.assertGreater(self.obs()['received_at'], 0)

    def test_session_change_rejects_late_state_and_revokes_binding(self):
        self.box.bind('physical-1', 's1', 'pick-1')
        self.send('state', self.state)
        self.send('event', self.event)
        self.send('state', dict(self.state, robot_session='s2', ts=1))
        self.send('state', dict(self.state, ts=15))
        self.send('event', self.event)
        self.assertNotIn('physical-1', self.box.active)
        self.assertEqual(self.obs()['robot_session'], 's2')
        self.assertIsNone(self.obs()['event'])
        self.assertFalse(self.obs()['dispatch_enabled'])

    def test_different_or_missing_last_order_invalidates_an_existing_binding(self):
        for index, oid in enumerate(('previous', None)):
            self.box.bind('physical-1', 's1', 'pick-1')
            self.send('state', dict(self.state, ts=15 + 2 * index, order_id=oid, seq=1 if oid else None))
            self.assertNotIn('physical-1', self.box.active)
            self.send('state', dict(self.state, ts=16 + 2 * index))
            self.assertNotIn('physical-1', self.box.active)

    def test_events_are_correlated_deduplicated_and_do_not_release_inventory(self):
        self.send('state', self.state)
        self.send('event', self.event, True)
        self.send('event', self.event, qos=0)
        for change in (dict(order_id='other'), dict(map_id='x'), dict(seq=2), dict(robot_session='s2'),
                       dict(stopped_at='D02'), dict(event_id=[]), dict(cleared_resources='invalid')):
            self.send('event', dict(self.event, **change))
        self.assertIsNone(self.obs()['event'])
        self.send('event', self.event)
        self.assertEqual(self.obs()['event']['event_id'], 's1-1')
        self.send('event', self.event)
        self.send('event', dict(self.event, cleared_resources=[['node', 'N02']]))
        self.assertEqual(self.obs()['counts']['accepted'], 1)
        self.assertEqual(self.obs()['counts']['duplicate'], 1)
        self.assertEqual(self.obs()['counts']['conflict'], 1)
        self.assertIsNone(self.obs()['event'])
        self.assertEqual(self.box.db.execute('select count(*) from receipts').fetchone()[0], 0)

    def test_disconnect_and_offline_require_new_evidence(self):
        self.send('state', self.state)
        self.send('event', self.event)
        self.send('conn', b'offline')
        self.assertEqual(self.obs()['connection_report'], 'offline')
        self.send('state', dict(self.state, ts=11))
        self.assertFalse(self.obs()['fresh'])
        self.send('conn', b'online')
        self.send('state', dict(self.state, ts=12))
        self.assertTrue(self.obs()['fresh'])
        self.client.on_disconnect(self.client, None, None, reason(), None)
        self.assertIsNone(self.obs()['connection_report'])
        self.connect()
        self.send('state', dict(self.state, ts=12))
        self.assertFalse(self.obs()['fresh'])
        self.assertIsNone(self.obs()['event'])
        self.send('state', dict(self.state, ts=13))
        self.send('event', self.event)
        self.assertIsNone(self.obs()['event'])

    def test_old_order_or_old_event_cannot_replace_new_order(self):
        self.send('state', self.state)
        self.send('event', self.event)
        self.send('state', dict(self.state, ts=11, seq=2, released_until='D02'))
        self.send('state', dict(self.state, ts=12))
        self.send('event', self.event)
        self.assertEqual(self.obs()['seq'], 2)
        self.assertIsNone(self.obs()['event'])
        self.now += 4
        self.send('event', dict(self.event, event_id='s1-2', seq=2, stopped_at='D02'))
        self.assertIsNone(self.obs()['event'])

    def test_local_api_requires_existing_access_policy(self):
        path = '/robots/physical-observations'
        with patch.dict(app.state._state, mqtt_service=self.service), patch.dict(
                os.environ, AGV_OBSERVATION_API_TOKEN=TOKEN):
            self.assertEqual(asyncio.run(call(path, client='192.0.2.1'))[0], 403)
            self.assertEqual(asyncio.run(call(path))[0], 401)
            headers = [(b'host', b'127.0.0.1'), (b'authorization', ('Bearer ' + TOKEN).encode())]
            status, h = asyncio.run(call(path, headers=headers))
            self.assertEqual(status, 200)
            self.assertEqual(h[b'cache-control'], b'no-store')
