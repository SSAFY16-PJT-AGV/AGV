import unittest
from unittest.mock import Mock

from server.physical_mqtt_transport import PhysicalMqttTransport
from server.physical_task_inbox import PhysicalTaskInbox
from server.tests.test_physical_dispatch import order


class OneShot(unittest.TestCase):
    def setUp(self):
        self.box = PhysicalTaskInbox(':memory:')
        self.addCleanup(self.box.close)
        self.box.bind('physical-1', 's1', 'pick-1')
        self.fake = Mock(return_value=True)
        self.live = Mock(return_value=('s1', 2, True, True, True))
        self.transport = PhysicalMqttTransport(self.box, self.live, self.fake, enabled=True)

    def send(self):
        return self.transport.send_once('physical-1', 's1', order())

    def test_disabled_by_default(self):
        self.transport = PhysicalMqttTransport(self.box, self.live, self.fake)
        self.assertEqual('blocked', self.send())
        self.fake.assert_not_called()

    def test_session_switch_blocks_publish(self):
        for state in [('s2', 2, True, True, True), ('s1', 2, True, False, True), ('s1', 2, True, True, False)]:
            self.live.return_value = state
            self.assertEqual('blocked', self.send())
        self.live.side_effect = [('s1', 2, True, True, True), ('s1', 3, True, True, True)]
        self.assertEqual('uncertain', self.send())
        self.fake.assert_not_called()

    def test_ambiguous_ack_never_retries(self):
        self.fake.side_effect = TimeoutError
        self.assertEqual('uncertain', self.send())
        self.transport = PhysicalMqttTransport(self.box, self.live, self.fake, enabled=True)
        self.assertEqual('blocked', self.send())
        self.fake.assert_called_once()

    def test_ack_does_not_complete(self):
        self.assertEqual('pending', self.send())
        self.assertEqual('blocked', self.send())
        self.fake.assert_called_once()
