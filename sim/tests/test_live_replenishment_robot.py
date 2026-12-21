"""Validate the virtual peer's startup contract without opening any device."""
import json
from pathlib import Path
import tempfile
import unittest

from sim.live_replenishment_robot import _check_isolation, initial_navigation, read_inventory
from sim.mat import task_demo


class VirtualPeerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads(Path(task_demo.MAP).read_text(encoding='utf-8'))

    def test_parked_start_requires_a_real_virtual_warmup_route(self):
        nav, pose, warmup = initial_navigation(self.raw, 'D07', 'E_D07')
        self.assertTrue(warmup)
        self.assertEqual(nav.route, ['N07', 'D07'])
        self.assertEqual(nav.target, 'D07')
        self.assertIsNone(nav.at_node)
        self.assertEqual(pose, (148, 380, 90))

    def test_normal_start_waits_for_server(self):
        nav, pose, warmup = initial_navigation(self.raw, 'N01', 'E12')
        self.assertFalse(warmup)
        self.assertIsNone(nav.route)
        self.assertEqual(pose, (300, 868, 0))
        with self.assertRaises(ValueError):
            initial_navigation(self.raw, 'N01', 'E11')

    def test_virtual_id_and_isolated_port_required(self):
        _check_isolation(20031, 'physical-test-1')
        for port, robot_id in ((1883, 'physical-test-1'), (20031, 'physical-1'),
                               (8883, 'physical-test-1'), (1000, 'physical-test-1')):
            with self.assertRaises(ValueError):
                _check_isolation(port, robot_id)

    def test_fixture_local_slot_numbers_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'inventory.json'
            path.write_text('{"N01":{"2":"tissue"}}', encoding='utf-8')
            self.assertEqual(read_inventory(path), {'N01': {2: 'tissue'}})
            path.write_text('{"N02":{"5":"milk"}}', encoding='utf-8')
            with self.assertRaises(ValueError):
                read_inventory(path)


if __name__ == '__main__':
    unittest.main()
