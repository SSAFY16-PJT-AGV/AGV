"""Memory-only report checks. No access to private trial folders is required."""
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from agv.nav import NavMap
from field02 import calibration_report as report
from field02.east_drive import crossing_speed


class TestCalibrationReport(unittest.TestCase):
    def setUp(self):
        self.origin = 'a'*32
        self.stop = uuid.uuid5(uuid.UUID(self.origin), 'yellow-offset').hex
        trace = [[i/5., 150., [105+6*i, min(239, 200+6*i)]] for i in range(24)]
        speed = dict(crossing_speed(trace), robot='physical-2', trial_id=self.origin,
                     source='post_run_yellow_edges')
        self.source = Path('virtual-trials')
        self.files = {
            self.source/self.origin/'speed.json': speed,
            self.source/self.origin/'result.json': {'return_trace': trace},
            self.source/self.stop/'result.json': dict(goal_mm=110, estimated_mm=110.6, offset_mm=110.6,
                reference='27B yellow crossing', measured_mm_s=speed['mm_s'],
                motion_detected=True, stop_commanded=True),
            self.source/self.stop/'arrival.json': dict(trial_id=self.stop, robot='physical-2', target='N06',
                motion_detected=True, stop_commanded=True, stopped_confirmed=True, reached_confirmed=True,
                reason='정중앙 private-note', motion_confirmed_at=123456789.)
        }

    def summary(self):
        with patch.object(Path, 'glob', return_value=[self.source/self.origin/'speed.json']), \
                patch.object(Path, 'is_dir', return_value=True), \
                patch.object(Path, 'is_symlink', return_value=False), \
                patch.object(report, '_read', side_effect=self.files.__getitem__):
            return report.report(self.source)

    def test_map_distances_and_no_spur(self):
        graph = NavMap.load(str(report.MAP))
        data = report._route(graph)
        self.assertEqual(data['nodes'], ['N06', 'J06', 'J07', 'N03', 'N02'])
        self.assertEqual([data[k] for k in ('n06_to_n03_mm', 'n03_to_n02_mm', 'total_mm')],
                         [797.4, 361.5, 1158.9])
        graph.edges['E8']['spur'] = True
        with self.assertRaises(ValueError):
            report._route(graph)

    def test_one_crossing_is_not_eight_independent_runs(self):
        data = self.summary()
        self.assertEqual(data['speed_27b']['rows'], 8)
        self.assertEqual(data['speed_27b']['crossings'], 1)
        self.assertEqual(data['speed_27b']['range_mm_s'], 0.)
        centered = data['stop_28']
        self.assertEqual(centered['operator_centered_stops'], 1)
        self.assertEqual(centered['estimated_mm'], 110.6)
        for key in ('center_error_mm', 'measured_distance_mm', 'repeatability_mm'):
            self.assertIsNone(centered[key])

    def test_invalid_speed_cannot_support_offset(self):
        self.files[self.source/self.origin/'speed.json']['mm_s'] += 1
        data = self.summary()
        self.assertIsNone(data['speed_27b'])
        self.assertIsNone(data['stop_28'])

    def test_unconfirmed_stop_preserves_valid_speed(self):
        self.files[self.source/self.stop/'arrival.json']['reached_confirmed'] = False
        data = self.summary()
        self.assertIsNotNone(data['speed_27b'])
        self.assertIsNone(data['stop_28'])
        self.assertNotIn('현장에서 1회 확인', report.text_report(data))

    def test_no_private_information_in_cli(self):
        data = self.summary()
        for flags in ([], ['--json']):
            stream = io.StringIO()
            with patch.object(report, 'report', return_value=data), contextlib.redirect_stdout(stream):
                self.assertEqual(report.main(flags), 0)
            text = stream.getvalue()
            for value in (self.origin, self.stop, 'private-note', '123456789', 'virtual-trials'):
                self.assertNotIn(value, text)
            if flags:
                self.assertEqual(json.loads(text), data)

    def test_missing_records_do_not_invent_measurements(self):
        with patch.object(Path, 'glob', return_value=[]):
            data = report.report(self.source)
        self.assertIsNone(data['speed_27b'])
        self.assertIsNone(data['stop_28'])
        self.assertIn('1158.9', report.text_report(data))


if __name__ == '__main__':
    unittest.main()
