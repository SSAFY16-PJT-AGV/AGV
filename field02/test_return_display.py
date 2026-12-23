"""Display-only projection. All sensor samples and trial directories are temporary."""
import ast
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from field02 import trial_display as display
from server.map_tracking import DisplayMap
from server.trial_tracking import overlay


class ReturnDisplayTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(display, 'ROOT', self.root))
        self.enterContext(patch.object(display, 'STATE', self.root))
        self.folder = self.root/'trials'/('d'*32)
        self.folder.mkdir(parents=True)
        self.sensor = self.root/'.venv'/'esp32-02.json'
        self.sensor.parent.mkdir()
        self.path = self.root/'display.json'
        self.layout = DisplayMap()
        self.snapshot = dict(state='waiting', robots=[], map_id='warehouse_01')
        self.clock = self.enterContext(patch.object(display.time, 'time', return_value=1000.))
        self.sample(10.)

    def sample(self, stamp):
        self.clock.return_value = 990.+stamp
        self.sensor.write_text(json.dumps(dict(timestamp=990.+stamp, raw=dict(sent=stamp))))

    def send(self, feed, stamp, value):
        self.sample(stamp)
        feed.receive('%s%.5f %.2f' % (feed.prefix, stamp, value))
        data = json.loads(self.path.read_bytes())
        self.assertEqual(data['kind'], 'frame')
        self.assertEqual(data['robot_id'], 'physical-2')
        self.assertEqual(data['trial_id'], self.folder.name)
        self.assertEqual(data['captured_at'], self.clock.return_value)
        self.assertIn(tuple(data['edge']), self.layout.lines)
        self.assertTrue(0. <= data['fraction'] <= 1.)
        return data

    def test_outbound_24_format_and_projection_unchanged(self):
        feed = display.CameraFeed(self.folder)
        self.assertEqual(feed.prefix, 'AGV_FRAME ')
        data = self.send(feed, 10., 165.)
        self.assertEqual(data['edge'], ['N03', 'N02'])
        self.assertAlmostEqual(data['fraction'], 165./350.)
        self.assertNotIn('yaw', data)
        self.assertEqual(json.loads((self.folder/'frames.jsonl').read_text()), [10.,165.,1000.,1000.])
        self.assertEqual(self.send(feed, 11., 370.)['fraction'], .995)

    def test_observed_turn_changes_only_yaw_at_fixed_offset(self):
        feed = display.CameraFeed(self.folder, 'turn')
        for i, yaw in enumerate((180., 129.5, 71., 0.)):
            data = self.send(feed, 10.+i, yaw)
            self.assertEqual(data['edge'], ['N02', 'N03'])
            self.assertAlmostEqual(data['fraction'], 185./350.)
            self.assertEqual(data['yaw'], yaw)
        self.assertFalse((self.folder/'arrival.json').exists())

    def test_straight_projection_has_no_jumps_at_real_or_display_junctions(self):
        feed = display.CameraFeed(self.folder, 'return')
        for i, mm in enumerate((0., 164.99, 165., 181.4, 285.49, 285.5, 577.1, 640.49,
                                640.5, 962.4, 965.)):
            data = self.send(feed, 10.+i, mm)
            pair = (['N02', 'N03'] if mm < 165. else ['N03', 'J07'] if mm < 285.5
                    else ['J07', 'J06'] if mm < 640.5 else ['J06', 'N06'])
            self.assertEqual(data['edge'], pair)
            state = overlay(self.snapshot, self.layout, path=self.path, now=1000.+i)
            pose, = state['robots']
            self.assertEqual((state['state'], pose['source']), ('live', 'trial_estimate'))
            self.assertAlmostEqual(pose['x'], .528+mm/1000., places=6)
            self.assertEqual((pose['y'], pose['yaw']), (.868, 0.))
            self.assertNotIn('last_stop', state)
        self.assertIs(overlay(self.snapshot, self.layout, path=self.path, now=1012.), self.snapshot)
        self.assertFalse((self.folder/'arrival.json').exists())

    def test_reject_stale_replayed_wrong_mode_and_reversed_samples(self):
        for mode, last, reverse, high in (('return', 400., 390., 966.), ('turn', 80., 100., 181.)):
            feed = display.CameraFeed(self.folder, mode)
            self.send(feed, 10., last)
            prior = self.path.read_bytes()
            for bad in ('10 60', '10.01 nan', '10.01 -1', '10.01 inf', '10.01 1 extra',
                        '10.01 '+str(high), '10.01 '+str(reverse), '10.5 70'):
                feed.receive(feed.prefix+bad)
            feed.receive('AGV_FRAME 10.02 40')
            feed.receive('AGV_FRAME '+('turn 10.03 80' if mode=='return' else 'return 10.03 40'))
            self.clock.return_value = 1001.
            feed.receive(feed.prefix+'11 '+str(last))
            self.assertEqual(self.path.read_bytes(), prior)
            self.assertEqual(feed.last, 10.)
        self.assertRaises(ValueError, display.CameraFeed, self.folder, 'reverse')
        self.assertRaises(ValueError, display.remote_frames, 'untrusted')

    def test_remote_emitter_only_writes_observations_when_ready(self):
        for mode, label, value in (('outbound', '', 95.), ('turn', 'turn ', 126.5),
                                   ('return', 'return ', 645.)):
            source = display.remote_frames(mode)
            ast.parse(source, feature_version=(3, 6))
            functions = {}
            exec(source, functions)
            emit = functions['trial_frame']
            with patch('select.select', return_value=([], [1], [])) as ready, \
                    patch('time.monotonic', return_value=10.) as clock, patch('os.write') as out:
                for bad in (None, True, -1., float('nan'), float('inf'), 2000.):
                    emit(bad)
                out.assert_not_called()
                emit(value)
                emit(value)
                clock.return_value = 10.2
                ready.return_value = ([], [], [])
                emit(value)
                expected = 'AGV_FRAME %s10.00000 %.2f\n' % (label, value)
                out.assert_called_once_with(1, expected.encode('ascii'))


if __name__ == '__main__':
    unittest.main()
