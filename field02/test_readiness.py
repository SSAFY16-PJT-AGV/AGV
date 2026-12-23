"""In-memory registration fixtures. No real settings, credentials or processes."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from field02 import readiness


TARGET = 'fixture@machine-b.invalid'
TICKET = 'a2'*16
ENV = 'JETSON_02_SSH_TARGET='+TARGET+'\nAGV_JETSON_02=physical-2\n'


class LocalRecords(unittest.TestCase):
    def setUp(self):
        self.root = Path('virtual-checkout').absolute()
        self.env = self.root/'.env.pi'
        self.files = {self.env: ENV}
        self.session = self.root/'.field/02'/('transit-'+TICKET)
        self.enterContext(patch.object(readiness, 'ROOT', self.root))
        self.enterContext(patch.object(readiness, '_read', side_effect=lambda path: self.files.get(path, '')))
        self.enterContext(patch.object(Path, 'glob', lambda path, spec:
                                      [self.session] if path == self.session.parent else []))
        self.enterContext(patch.object(Path, 'resolve', lambda path, **kw: path))
        self.enterContext(patch.object(Path, 'open', side_effect=AssertionError('no actual files')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))

    def record(self, path, data):
        self.files[path] = json.dumps(data)

    def setup_pair(self):
        self.record(self.session/'session/session.json', dict(slot='02', robot_id='physical-2'))
        self.record(self.session/'setup.json', dict(ticket=TICKET, target_sha=hashlib.sha256(TARGET.encode()).hexdigest()))
        self.record(self.session/'west-receiver.json', dict(motion=False, ack=[1, 1]))

    def test_slot_one_can_use_default_identity_but_not_west_commands(self):
        one, two = readiness.summary()
        self.assertFalse(one['registered'])
        self.assertTrue(two['registered'])
        self.assertFalse(two['session_record'])
        self.files[self.env] += 'JETSON_01_SSH_TARGET=example@machine-a.invalid\n'
        one, two = readiness.summary()
        self.assertTrue(one['registered'])
        self.assertTrue(one['identity_ok'])
        self.assertFalse(one['identity_explicit'])
        self.assertFalse(one['west_supported'])
        self.assertTrue(two['west_supported'])
        self.assertIn('지원하지 않습니다', ' '.join(one['notes']))

    def test_reject_same_device_even_with_different_account_and_case(self):
        self.files[self.env] = ENV+'JETSON_01_SSH_TARGET=other@MACHINE-B.invalid.\n'
        self.assertFalse(any(row['registered'] for row in readiness.summary()))
        self.files[self.env] = ENV+'PI_SSH_TARGET=other@MACHINE-B.invalid\n'
        self.assertFalse(readiness.summary()[1]['distinct'])
        self.files[self.env] = ENV+'AGV_JETSON_01=physical-2\n'
        self.assertFalse(any(row['identity_ok'] for row in readiness.summary()))

    def test_slot_two_needs_explicit_matching_identity_and_one_literal_target(self):
        for text in ('', 'JETSON_02_SSH_TARGET='+TARGET, ENV+ENV, ENV.replace('physical-2', 'physical-1'),
                     ENV.replace(TARGET, 'bad'), ENV.replace(TARGET, 'user@localhost'),
                     ENV.replace(TARGET, 'user@999.999.0.0'), ENV.replace(TARGET, '${REMOTE}')):
            with self.subTest(text=text):
                self.files[self.env] = text
                self.assertFalse(readiness.summary()[1]['registered'])

    def test_camera_and_motion_records_must_be_specific_to_robot(self):
        folder = self.root/'agv/config/robots/physical-2'
        self.record(folder/'camera_calib.json', dict(model='fisheye', K=[[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                                                     D=[0, 0, 0, 0], capture_size=[640, 480], runtime_size=[320, 240]))
        config = dict(arm=dict(drive_measured_deg={'1': 0., '5': 25.}), robot=dict(id='physical-2'),
                      geom=dict(ctrl_ahead_mm=200, patch_ahead_mm=180), patch=dict(length_mm=100))
        self.record(folder/'explore.json', config)
        one, two = readiness.summary()
        self.assertFalse(one['camera_calibration'] or one['drive_calibration'])
        self.assertTrue(two['camera_calibration'] and two['drive_calibration'])
        for value in (dict(geom=None), dict(robot=dict(id='physical-1')),
                      dict(patch=dict(length_mm=True)), dict(arm=None)):
            self.record(folder/'explore.json', dict(config, **value))
            self.assertFalse(readiness.summary()[1]['drive_calibration'])

    def test_transfer_is_not_live_verification(self):
        self.setup_pair()
        self.record(self.session/'west-pending.json', dict(pending=True, ticket=TICKET, motion=False))
        row = readiness.summary()[1]
        self.assertTrue(row['session_record'] and row['receiver_record'])
        self.assertFalse(row['pending_transfer'])
        del self.files[self.session/'west-receiver.json']
        row = readiness.summary()[1]
        self.assertTrue(row['pending_transfer'])
        self.assertFalse(row['receiver_record'])
        self.files[self.env] = ENV.replace('machine-b', 'another')
        row = readiness.summary()[1]
        self.assertFalse(row['receiver_record'] or row['session_record'] or row['pending_transfer'])

    def test_fixed_public_output_only(self):
        self.setup_pair()
        self.files[self.env] += 'SECRET=must-remain-private\n'
        output = io.StringIO()
        with redirect_stdout(output):
            rows = readiness.summary()
            self.assertEqual(output.getvalue(), '')
            readiness.display()
        self.assertIn('준비 순서', output.getvalue())
        self.assertEqual([r['slot'] for r in rows], ['01', '02'])
        for row in rows:
            self.assertTrue(all(type(v) is bool for k, v in row.items() if k not in ('slot', 'notes')))
        combined = repr(rows)+output.getvalue()
        for private in ('machine-b', 'fixture', 'must-remain-private', 'physical-2', TICKET,
                        hashlib.sha256(TARGET.encode()).hexdigest(), str(self.root)):
            self.assertNotIn(private, combined)


if __name__ == '__main__':
    unittest.main()
