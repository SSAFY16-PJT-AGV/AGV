import unittest
from pathlib import Path
from agv import observation_probe as probe


class ObservationProbeTests(unittest.TestCase):
    def test_unmeasured_fields_and_id_are_explicit(self):
        root = Path(__file__).resolve().parents[2]
        report = probe.state(root, 's1', 123.)
        self.assertEqual('mat_ssafy_v3@v0', report['map_id'])
        self.assertEqual('s1', report['robot_session'])
        self.assertEqual('OBSERVATION_ONLY', report['status'])
        for key in ('last_node', 'pose', 'battery', 'order_id', 'seq', 'carrying'):
            self.assertIsNone(report[key])

    def test_bad_map_never_becomes_a_heartbeat(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'maps').mkdir()
            (root / 'maps/mat_ssafy_v3.json').write_bytes(b'{"map_id":"mat_ssafy_v3","version":0}')
            with self.assertRaises(ValueError):
                probe.state(root, 's1', 1.)
