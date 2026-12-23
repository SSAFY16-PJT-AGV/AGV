"""Local ASGI exercises with an inert gripper mock. No worker or device."""
import json
import unittest
from unittest.mock import Mock

from field02.grip02 import GRIP_CONFIRMATIONS
from field02.operator_console import MARK
from server.tests import test_field_console as harness


class EmptyGripTests(unittest.TestCase):
    bind = harness.FieldConsoleTests.bind
    select = harness.FieldConsoleTests.select
    call = harness.FieldConsoleTests.call

    def setUp(self):
        harness.FieldConsoleTests.setUp(self)
        self.bridge.supports_grip = True
        self.bridge.grip = Mock(side_effect=self.record)
        self.bridge.stop_grip = Mock()
        self.bridge.trial = 'a' * 32
        self.consent = dict.fromkeys(GRIP_CONFIRMATIONS, True)
        self.consent['robot'] = 'physical-2'

    def record(self, consent):
        self.assertTrue((self.folder / MARK).is_file())
        self.assertEqual(consent, self.consent)
        self.bridge.approved = True
        self.bridge.state = 'gripping'

    def request(self):
        state = self.call()
        self.assertTrue(state['allow_grip'])
        self.assertRegex(state['grip_nonce'], '^[A-Za-z0-9_-]{24}$')
        body = dict(command='empty_grip_02', confirmed=True, consent=self.consent, nonce=state['grip_nonce'])
        self.assertLessEqual(len(json.dumps(body).encode()), 512)
        return body

    def test_explicit_arm_only_once_and_stop_remains_available(self):
        body = self.request()
        self.bridge.grip.assert_not_called()
        state = self.call('command', body)
        self.assertEqual(state['bridge']['state'], 'gripping')
        self.assertIsNone(state['grip_nonce'])
        for key in ('sent', 'allow_plan', 'allow_move', 'allow_prepare', 'allow_grip', 'allow_reconnect'):
            self.assertFalse(state[key])
        self.call('command', body, code=409)
        self.call('plan', harness.PLAN, code=409)
        self.call('prepare', harness.PREPARE, code=409)
        self.call('command', harness.MOVE, code=409)
        self.call('reconnect', harness.PREPARE, code=409)
        self.viewer = self.svc.link = False
        self.svc.operator_stop = Mock()
        self.call('command', harness.STOP)
        self.bridge.stop_grip.assert_called_once_with()
        self.svc.operator_stop.assert_not_called()
        for result in ('grip_failed', 'grip_done'):
            self.bridge.state = result
            self.assertEqual(self.call()['bridge']['state'], result)
            self.call('command', body, code=409)
        self.bridge.grip.assert_called_once_with(self.consent)
        self.svc.client.publish.assert_not_called()

    def test_requires_exact_literal_approvals_and_authenticated_local_browser(self):
        body = self.request()
        self.call('command', body, code=403, secret='other')
        self.call('command', body, code=403, origin='http://example.invalid')
        for k in GRIP_CONFIRMATIONS:
            for value in (False, 1, 'true', None):
                with self.subTest(k=k, value=value):
                    self.call('command', dict(body, consent=dict(self.consent, **{k:value})), code=400)
        for changes in (dict(confirmed=1), dict(consent={}), dict(command='정지'),
                        dict(consent=dict(self.consent, robot='physical-1')),
                        dict(consent=dict(self.consent, exclusive_bus=True))):
            self.call('command', dict(body, **changes), code=400)
        self.call('command', dict(command='empty_grip_02', confirmed=True), code=400)
        duplicate = json.dumps(body).replace('"empty": true', '"empty": false, "empty": true')
        self.call('command', duplicate.encode(), code=400)
        self.bridge.grip.assert_not_called()
        self.svc.client.publish.assert_not_called()

    def test_requires_current_receiver_and_unexpired_unused_offer(self):
        body = self.request()
        self.call('command', dict(body, nonce=None), code=409)
        self.call('command', dict(body, nonce='a' * 24), code=409)
        self.bridge.trial = 'b' * 32
        self.call('command', body, code=409)
        body = self.request()
        self.now += 90.
        self.svc.watchers[1] = self.now
        self.call('command', body, code=409)
        body = self.request()
        self.call('plan', harness.PLAN)
        self.call('command', body, code=409)
        self.call('prepare', harness.PREPARE)
        self.assertFalse(self.call()['allow_grip'])
        self.bridge.grip.assert_not_called()

    def test_proof_lost_before_dispatch(self):
        for obj, field, value in ((self.bridge, 'supports_grip', 1), (self.bridge, 'state', 'connecting'),
                                  (self.svc, 'link', False), (self, 'viewer', False),
                                  (self.svc, 'watchers', {}), (self.svc.m, 'order', {'seq':1})):
            with self.subTest(field=field):
                body = self.request()
                old = getattr(obj, field)
                setattr(obj, field, value)
                self.assertFalse(self.call()['allow_grip'])
                self.call('command', body, code=409)
                setattr(obj, field, old)
                self.call('command', body, code=409)
        self.bridge.grip.assert_not_called()
        self.svc.client.publish.assert_not_called()

    def test_uncertain_handoff_does_not_restore_approval(self):
        body = self.request()
        self.bridge.grip.side_effect = OSError('receiver gone')
        self.call('command', body, code=409)
        self.call('command', body, code=409)
        self.assertFalse(self.call()['allow_plan'])
        self.bridge.grip.assert_called_once()
        self.svc.client.publish.assert_not_called()


if __name__ == '__main__':
    unittest.main()
