"""Subscription proof tests with no real MQTT client, sockets, or TLS sessions."""
from contextlib import redirect_stdout
import io
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from field02.paired_relay import verify_mqtt_subscriptions


TRIAL = 'a1'*16


class ProbeTests(unittest.TestCase):
    def setUp(self):
        paho = ModuleType('paho')
        paho.mqtt = ModuleType('paho.mqtt')
        paho.mqtt.client = ModuleType('paho.mqtt.client')
        self.client = Mock()
        self.factory = paho.mqtt.client.Client = Mock(return_value=self.client)
        self.enterContext(patch.dict(sys.modules, {'paho': paho, 'paho.mqtt': paho.mqtt,
                                                   'paho.mqtt.client': paho.mqtt.client}))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no relay')))
        self.client.connect.return_value = 0
        self.client.subscribe.return_value = (0, 24)
        self.client.loop.side_effect = self.loop
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def loop(self, timeout):
        name, args = self.events.pop(0)
        if name == 'disconnect':
            return 7
        if name:
            getattr(self.client, 'on_'+name)(self.client, None, *args)
        return 0

    def test_only_matching_pair_of_qos_one_grants(self):
        self.events = [('connect', ({}, 0)), ('subscribe', (24, (1, 1))), ('', ())]
        verify_mqtt_subscriptions(TRIAL)
        self.factory.assert_called_once_with(client_id='probe-'+TRIAL[:12], clean_session=True)
        self.client.connect.assert_called_once_with('127.0.0.1', 28959, keepalive=8)
        self.client.subscribe.assert_called_once_with([('agv/physical-2/order', 1),
                                                       ('agv/physical-2/hold', 1)])
        self.client.publish.assert_not_called()
        self.client.disconnect.assert_called_once_with()
        self.assertEqual(self.output.getvalue(), 'FIELD_SUBSCRIBED '+TRIAL+'\n')

    def test_denied_incomplete_wrong_duplicate_or_retained(self):
        connect = ('connect', ({}, 0))
        ack = ('subscribe', (24, (1, 1)))
        bad = [[('connect', ({}, 5))], [ack], [connect, connect], [connect, ('disconnect', ())],
               [connect, ('subscribe', (25, (1, 1)))], [connect, ack, ack],
               [connect, ack, ('message', (object(),))], [connect, ack, ('disconnect', ())]]
        for qos in ((1,), (0, 1), (1, 2), (128, 1), (1, 1, 1), (True, True)):
            bad.append([connect, ('subscribe', (24, qos))])
        for events in bad:
            with self.subTest(events=events):
                self.events = list(events)
                self.assertRaises(RuntimeError, verify_mqtt_subscriptions, TRIAL)
                self.assertEqual(self.output.getvalue(), '')
        self.assertEqual(self.client.disconnect.call_count, len(bad))
        self.client.publish.assert_not_called()

    def test_timeout_is_not_a_receipt(self):
        with patch('time.monotonic', side_effect=[1., 11.]):
            self.assertRaises(RuntimeError, verify_mqtt_subscriptions, TRIAL)
        self.client.disconnect.assert_called_once_with()
        self.assertEqual(self.output.getvalue(), '')

    def test_invalid_trial_cannot_print_or_connect(self):
        for trial in (None, '', TRIAL.upper(), TRIAL+'\n', TRIAL+' invalid'):
            self.assertRaises(ValueError, verify_mqtt_subscriptions, trial)
        self.factory.assert_not_called()
        self.assertEqual(self.output.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
