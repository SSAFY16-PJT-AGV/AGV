"""Camera-only runtime and native shelf transition verification."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from server.live_mqtt import LiveMqtt
from server.live_runtime import LiveRuntime
from server.tools.field_broker import field_permissions
from server.tools.phase1_shelf_probe import Phase1ShelfProbe
from server.tests.test_live_mqtt import FakeClient, camera_frame, packet
from server.tests.test_live_runtime import MAP, Clock, Transport, slot


def shelf_message(occupied, product=None):
    data = dict(shelf_id='SHELF_MILK', slot_index=0, occupied=occupied)
    if product is not None:
        data['product_type'] = product
    return json.dumps(dict(type='shelf.inventory', schema_version='1.0', data=data))


def status(state, product=None, stamp=1., *, fresh=True, generation=1, dispatch=False):
    row = dict(slot_id=5, state=state, product_type=product, observed_at=stamp, fresh=fresh,
               observer='camera:shelf-n02-camera')
    return dict(dispatch_enabled=dispatch, robots={}, routes=[], mqtt=dict(ready=True, generation=generation),
                inventory=dict(jobs=[], claims=[], slots=[row]))


class Phase1ProbeTests(unittest.TestCase):
    def test_needs_fresh_matching_camera_state_and_new_native_messages(self):
        probe = Phase1ShelfProbe()
        probe.accept(shelf_message(False))
        self.assertIsNone(probe.confirm(status('empty', fresh=False)))
        self.assertEqual(probe.confirm(status('empty'))['state'], 'empty')
        probe.accept(shelf_message(True, 'Milk'))
        self.assertIsNone(probe.confirm(status('unknown', stamp=2.)))
        self.assertIsNone(probe.confirm(status('occupied', 'milk', stamp=1.)))
        self.assertEqual(probe.confirm(status('occupied', 'milk', stamp=2.))['state'], 'occupied')
        self.assertIsNone(probe.confirm(status('empty', stamp=3.)))
        probe.accept(shelf_message(False))
        self.assertEqual(probe.confirm(status('empty', stamp=3.))['state'], 'empty')
        self.assertTrue(probe.complete)
        self.assertEqual([item['wire_index'] for item in probe.confirmations], [1, 2, 3])

    def test_does_not_count_other_camera_generation_or_robot_dispatch(self):
        probe = Phase1ShelfProbe()
        probe.accept(shelf_message(False))
        wrong = status('empty')
        wrong['inventory']['slots'][0]['observer'] = 'robot:physical-1'
        self.assertIsNone(probe.confirm(wrong))
        with self.assertRaisesRegex(RuntimeError, 'dispatch disabled'):
            probe.confirm(status('empty', dispatch=True))
        probe.confirm(status('empty'))
        with self.assertRaisesRegex(RuntimeError, 'generation changed'):
            probe.confirm(status('empty', generation=2))
        with self.assertRaisesRegex(RuntimeError, 'robot message'):
            probe.accept(json.dumps(dict(type='robot.action', schema_version='1.0', data={})))

    def test_camera_only_runtime_updates_twin_without_any_robot(self):
        with TemporaryDirectory() as folder:
            root, clock = Path(folder), Clock()
            for options in (dict(dispatch_enabled=True, auto_observe=False),
                            dict(dispatch_enabled=False, auto_observe=True)):
                with self.assertRaisesRegex(ValueError, 'camera-only'):
                    LiveRuntime(root / 'bad-route.sqlite', root / 'bad-stock.sqlite', MAP, {},
                                {'N02': 'camera'}, transport_factory=Transport, **options)
            runtime = LiveRuntime(root / 'route.sqlite', root / 'stock.sqlite', MAP, {},
                                  {'N02': 'camera'}, dispatch_enabled=False, auto_observe=False,
                                  clock=clock, monotonic=clock, transport_factory=Transport)
            try:
                for count, product in enumerate((None, 'milk', None)):
                    clock.advance()
                    runtime.on_message('vision', 'N02', dict(camera_id='camera', capture_id=str(count),
                        captured_at=clock(), shelf_id='N02', slots=[slot(5, product), slot(6), slot(7), slot(8)]), 1)
                    runtime.tick()
                final = runtime.snapshot()
                self.assertEqual(final['robots'], {})
                self.assertEqual(final['routes'], [])
                self.assertEqual(final['inventory']['jobs'], [])
                self.assertEqual(runtime.mqtt.orders, [])
                _, messages = runtime.twin.events_since(0)
                selected = [m['data']['occupied'] for m in messages
                            if m['type'] == 'shelf.inventory' and m['data']['slot_index'] == 0]
                self.assertEqual(selected, [False, True, False])
            finally:
                runtime.stop()

    def test_empty_robot_allowlist_subscribes_only_camera_and_cannot_publish_order(self):
        client = FakeClient('receiver')
        received = []
        service = LiveMqtt('127.0.0.1', 1883, {}, {'N02': 'camera-02'}, enabled=True,
                           security=(None, None, None), client_factory=lambda _: client,
                           on_message=lambda *args: received.append(args), on_disconnect=lambda _: None)
        self.addCleanup(service.stop)
        service.start()
        self.assertEqual(client.subscriptions, [('vision/shelf/N02', 1)])
        client.grant()
        client.on_message(client, None, packet('vision/shelf/N02', camera_frame()))
        self.assertEqual(received[0][:2], ('vision', 'N02'))
        with self.assertRaisesRegex(ValueError, 'not in the live allowlist'):
            service.publish_order('physical-1', {})

    def test_camera_only_broker_has_no_robot_accounts_or_order_acl(self):
        fixture = {'robots': {}, 'cameras': {'N02': 'camera'}, 'dispatch_enabled': False, 'auto_observe': False}
        roles, robots, cameras = field_permissions(fixture)
        self.assertEqual(robots, {})
        self.assertEqual(set(roles), {'controller', cameras['camera']['role']})
        self.assertFalse(any(rule.startswith('write agv/') for rules in roles.values() for rule in rules))
        self.assertIn('read vision/shelf/N02', roles['controller'])
        self.assertEqual(roles[cameras['camera']['role']], ['write vision/shelf/N02', 'write vision/markers/N02'])
        with self.assertRaisesRegex(ValueError, 'camera-only'):
            field_permissions(dict(fixture, dispatch_enabled=True))


if __name__ == '__main__':
    unittest.main()
