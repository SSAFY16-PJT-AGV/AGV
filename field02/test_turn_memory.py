"""Offline PC turn history. Synthetic evidence, fake settings and a mocked config writer."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from field02 import turn_memory as memory


TRIAL = 'ac'*16
STOP = 'E10 pivot stopped at stripe; verify heading'


def write(folder, name, data):
    (folder/name).write_text(json.dumps(data), encoding='utf8')


def photo(folder, center):
    frame = np.full((240, 320, 3), 220, np.uint8)
    if center is not None:
        frame[:, center-10:center+10] = 25
    ok, encoded = cv2.imencode('.jpg', frame)
    if not ok:
        raise AssertionError('synthetic image encoding')
    (folder/'last.jpg').write_bytes(encoded.tobytes())


def observation(trial_id=TRIAL, reason=STOP):
    return dict(trial_id=trial_id, robot='physical-2', target='N06', motion_detected=True,
                motion_confirmed_at=1700000000., motion_source='floor_camera', reason=reason,
                stop_commanded=True, stopped_confirmed=True, reached_confirmed=False)


class TurnMemoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root/'.field'/'02'
        self.trials = self.state/'trials'
        self.trials.mkdir(parents=True)
        self.config = self.root/'agv/config/robots/physical-2/explore.json'
        self.config.parent.mkdir(parents=True)
        self.original = dict(robot={'id':'physical-2'}, turn_profiles={'right':{'verified':False}})
        write(self.config.parent, self.config.name, self.original)
        self.enterContext(patch.object(memory, 'ROOT', self.root))
        self.enterContext(patch.object(memory, 'STATE', self.state))
        self.enterContext(patch.object(memory.robotcfg, 'robot_config_path', return_value=str(self.config)))
        self.update = self.enterContext(patch.object(memory.robotcfg, 'update'))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no connections')))
        self.enterContext(patch('cv2.VideoCapture', side_effect=AssertionError('no devices')))

    def future(self):
        self.folder = self.trials/TRIAL
        self.folder.mkdir()
        self.result = dict(action='turn_left', turn_side='left', pivot_command=[-.22, .22],
                           turn_motion=True, empty_seen=True, motion_detected=True, stop_commanded=True,
                           remainder=False, final_alignment=False, angle_sensor=False, reason=STOP,
                           command_count=20, frames=21, elapsed_s=1.068, last_command_s=1.012,
                           command_span_s=1.0036,
                           turn_trace=[[.02, [175.], .055], [.22, [210.], .03], [.42, [], .0],
                                       [.62, [], .0], [.82, [90.], .0], [1.02, [160.], .0]])
        write(self.folder, 'result.json', self.result)
        write(self.folder, 'evidence.json', dict(observation(), stopped_confirmed=False))
        write(self.folder, 'confirmed.json', observation(reason='operator observed full turn and stop'))
        (self.folder/'exit.txt').write_text('0')
        photo(self.folder, 160)

    def test_reconstruct_history_without_combining_or_inventing_times(self):
        notes = ['약 90도 좌회전', '약 45도 추가 좌회전', '약 20~30도 초과', '우측 보정']
        results = [dict(action='turn_left', elapsed_s=8.052), None,
                   dict(action='turn_left', command_span_s=5.4837, pivot_command=[-.22,.22]),
                   dict(action='trim_right', turn_side='right', command_span_s=1.5163,
                        pivot_command=[.22,-.22])]
        for trial_id, note, result in zip(memory.HISTORY, notes, results):
            folder = self.trials/trial_id
            folder.mkdir()
            (folder/'exit.txt').write_text('255' if result is None else '0')
            write(folder, 'confirmed.json', observation(trial_id, note))
            if result is not None:
                write(folder, 'result.json', result)
            with self.assertRaises(ValueError):
                memory.record_profile(trial_id, operator_confirmed=True)
        other = self.trials/('a'*32)
        other.mkdir()
        write(other, 'result.json', dict(reason='straight'))
        before = {f: f.read_bytes() for f in self.trials.glob('*/*')}
        dest = self.state/'turn-history.json'
        with redirect_stdout(io.StringIO()):
            self.assertEqual(memory.main(['--dry-run']), 0)
            self.assertFalse(dest.exists())
            self.assertEqual(memory.main([]), 0)
        data = json.loads(dest.read_bytes())
        self.assertEqual(data['candidates'], [])
        self.assertEqual(len(data['trials']), 4)
        b, c, d, e = sorted(data['trials'], key=lambda row:row['label'])
        self.assertEqual((b['elapsed_s'], b['command_span_s'], b['pivot_command']), (8.052,None,None))
        self.assertEqual(b['source_only_command'], [-.22, .22])
        self.assertEqual(b['operator']['angle_deg'], 90)
        self.assertEqual((c['exit_code'], c['elapsed_s'], c['command_span_s']), (255,None,None))
        self.assertEqual(c['operator']['angle_kind'], 'additional')
        self.assertEqual(d['operator']['angle_deg'], [20,30])
        self.assertEqual(d['operator']['angle_kind'], 'overshoot')
        self.assertEqual([d['command_span_s'], e['command_span_s']], [5.4837,1.5163])
        self.assertNotIn('angle_deg', e['operator'])
        self.assertEqual(before, {f: f.read_bytes() for f in self.trials.glob('*/*')})
        self.update.assert_not_called()

    def test_one_approved_run_uses_command_span_and_preserves_other_side(self):
        self.future()
        self.assertEqual(memory.history()['candidates'], [TRIAL])
        for confirmation in (False, 1, 'yes'):
            with self.assertRaises(ValueError):
                memory.record_profile(TRIAL, operator_confirmed=confirmation)
        self.update.assert_not_called()
        profile = memory.record_profile(TRIAL, operator_confirmed=True)
        self.assertEqual(profile, dict(robot='physical-2', trial_id=TRIAL, verified=True,
                                       command=.22, duration_s=1.0036, side='left'))
        self.update.assert_called_once()
        self.assertEqual(self.update.call_args.args[0], str(self.config))
        self.assertEqual(self.update.call_args.kwargs, dict(robot='physical-2'))
        contents = json.loads(self.config.read_bytes())
        self.update.call_args.args[1](contents)
        self.assertEqual(contents['turn_profiles']['left'], profile)
        self.assertEqual(contents['turn_profiles']['right'], {'verified':False})
        self.assertEqual(json.loads(self.config.read_bytes()), self.original)

    def test_timeout_partial_boost_timing_and_unconfirmed_camera_never_create_profile(self):
        self.future()
        for change in (dict(reason='local timeout'), dict(remainder=True), dict(final_alignment=True),
                       dict(action='trim_right'), dict(turn_motion=False), dict(empty_seen=False),
                       dict(boosted=True), dict(interrupted=True), dict(motion_detected=1),
                       dict(command_count=19), dict(frames=22), dict(pivot_command=[-.23,.23]),
                       dict(command_span_s=float('nan')), dict(command_span_s=8.1),
                       dict(command_span_s=.5), dict(elapsed_s=1.8), dict(last_command_s=0.2),
                       dict(turn_trace=[]), dict(turn_side='right'),
                       dict(turn_trace=self.result['turn_trace'][:4]+[[.82,[235.],0.],[1.02,[160.],0.]])):
            write(self.folder, 'result.json', dict(self.result, **change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                memory.record_profile(TRIAL, operator_confirmed=True)
        write(self.folder, 'result.json', self.result)
        for x in (None, 85):
            photo(self.folder, x)
            with self.assertRaises(ValueError):
                memory.record_profile(TRIAL, operator_confirmed=True)
        self.update.assert_not_called()

    def test_revalidate_original_record_not_history_or_another_trial(self):
        self.future()
        write(self.state, 'turn-history.json', dict(candidates=[TRIAL]))
        for change in (dict(robot='physical-1'), dict(trial_id='b'*32),
                       dict(stop_commanded=False), dict(stopped_confirmed=False)):
            write(self.folder, 'confirmed.json', dict(observation(), **change))
            with self.assertRaises(ValueError):
                memory.record_profile(TRIAL, operator_confirmed=True)
        write(self.folder, 'confirmed.json', observation())
        (self.folder/'exit.txt').write_text('255')
        for trial_id in (TRIAL, '../'+TRIAL, TRIAL.upper()):
            with self.assertRaises(ValueError):
                memory.record_profile(trial_id, operator_confirmed=True)
        self.update.assert_not_called()


if __name__ == '__main__':
    unittest.main()
