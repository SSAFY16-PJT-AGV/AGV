import asyncio
import os
import unittest
from unittest.mock import Mock, patch

from server.tools import ultrasonic_live_probe as probe


class ProbeTests(unittest.TestCase):
    def test_probe_is_local_and_never_orders(self):
        with self.assertRaises(ValueError):
            asyncio.run(probe.run('0.0.0.0'))
        with patch.dict(os.environ, {'AGV_SIM_CONFIG': 'untrusted', 'AGV_PHYSICAL_EXECUTE': '1'}):
            with probe.environment(18884):
                token = os.environ['AGV_TWIN_UNREAL_TOKEN']
                self.assertNotIn('AGV_SIM_CONFIG', os.environ)
                self.assertNotEqual('1', os.environ.get('AGV_PHYSICAL_EXECUTE'))
            with probe.environment(18884):
                self.assertNotEqual(token, os.environ['AGV_TWIN_UNREAL_TOKEN'])
            self.assertEqual('untrusted', os.environ['AGV_SIM_CONFIG'])
        client = Mock()
        probe.position(client)
        client.publish.assert_called_once()
        self.assertEqual('agv/sim-r1/state', client.publish.call_args.args[0])

    def test_unknown_and_stale_pose_drop(self):
        for distance, age in [('UNKNOWN', 0), ('199', 0), ('1.99', 0), ('10', 1.1), ('10', -1)]:
            self.assertFalse(probe.valid(distance, age))
        self.assertTrue(probe.valid('2', 0))
        self.assertTrue(probe.valid('198.99', .9))
