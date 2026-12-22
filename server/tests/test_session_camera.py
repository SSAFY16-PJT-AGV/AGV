"""No network, hardware or authentication agent used."""
import ast
from contextlib import chdir, redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from server.tools import camera_bundle, jetson_patch as bridge, jetson_reader

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None


ROOT = Path(__file__).resolve().parents[2]
READER = Path(jetson_reader.__file__).read_bytes()


class CameraSessionTests(unittest.TestCase):
    def test_python36_camera_only_fallback(self):
        source = camera_bundle.session_reader(READER)
        ast.parse(source, feature_version=(3, 6))
        size, payload = camera_bundle.camera_files(ROOT).split(b'\n', 1)
        self.assertEqual(int(size), len(payload))
        hw, linecam, config = json.loads(payload)
        for part in (hw, linecam):
            ast.parse(part, feature_version=(3, 6))
            for forbidden in ('motordrv', 'set_arm_pose', 'make_motors', 'Follower', 'SCSCtrl'):
                self.assertNotIn(forbidden, part)
        self.assertLessEqual(set(json.loads(config)), {'camera', 'line', 'patch'})

    def test_no_prompt_and_disconnect_exits_for_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.venv').mkdir()
            self.enterContext(patch.object(bridge, 'ROOT', root))
            settings = self.enterContext(patch.object(bridge, 'dotenv_values'))
            self.enterContext(patch.dict(os.environ, AGV_SESSION_SSH='test-ssh', SSH_AUTH_SOCK='test-agent'))
            self.enterContext(patch('builtins.input', side_effect=AssertionError('interactive prompt')))
            self.enterContext(patch('builtins.open', side_effect=AssertionError('console opened')))
            self.enterContext(patch.object(bridge.time, 'sleep'))
            mqtt = self.enterContext(patch.object(bridge.mqtt, 'Client')).return_value
            mqtt.publish.return_value.rc = 0
            popen = self.enterContext(patch.object(bridge.subprocess, 'Popen'))
            ssh = popen.return_value.__enter__.return_value
            ssh.poll.return_value = 1
            package = self.enterContext(patch.object(camera_bundle, 'camera_files', return_value=b'package\n'))
            for mode, options, bound in (('installed', [], False),
                                         ('temporary', ['--loop-forward'], False),
                                         ('installed', ['--n06-right'], True)):
                with self.subTest(mode=mode):
                    settings.return_value = {'JETSON_01_SSH_TARGET': 'unit@host'}
                    if bound:
                        settings.return_value.update(AGV_RANGE_CALIBRATION_TARGET='unit@host',
                                                     AGV_RANGE_CALIBRATION_ROBOT='physical-1')
                    package.reset_mock()
                    ssh.stdin = io.BytesIO()
                    ssh.stdout = io.BytesIO(('AGV_CAMERA ' + mode +
                        '\nAGV_TILT [null,null]\nAGV_READY\nAGV_PATCH {"color":"green","line":true}\n').encode())
                    with self.assertRaisesRegex(RuntimeError, 'SSH'):
                        bridge.main(['--slot', '01', '--session', *options])
                    args = popen.call_args.args[0]
                    self.assertEqual(args[0], 'test-ssh')
                    self.assertIn('BatchMode=yes', args)
                    self.assertIn('StrictHostKeyChecking=yes', args)
                    self.assertNotIn('StrictHostKeyChecking=ask', args)
                    self.assertNotIn('cd ', args[-1])
                    self.assertNotIn('sudo', args[-1])
                    self.assertEqual(mqtt.publish.call_args.args[0], 'vision/jetson/physical-1/patch')
                    self.assertEqual(mqtt.publish.call_args.kwargs, dict(qos=0, retain=False))
                    self.assertEqual((root / '.venv/jetson-01.log').read_text().strip(), 'stopped')
                    request = b'RANGE\n' if bound else b'NEXT\n'
                    self.assertTrue(ssh.stdin.getvalue().endswith(request * 2))
                    self.assertEqual(package.called, mode == 'temporary')

    @unittest.skipUnless(cv2 is not None, 'OpenCV and numpy are needed to test the actual image detector')
    def test_real_detector_with_synthetic_frame_uses_temporary_files_then_cleans_up(self):
        # Reproduce the Jetson bootstrap in-process. No actual camera or timer.
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.enterContext(patch.object(Path, 'home', return_value=Path(tmp)))
            self.enterContext(patch.object(signal, 'alarm', create=True))
            self.enterContext(patch.object(sys, 'path', list(sys.path)))
            self.enterContext(patch.dict(sys.modules))
            for name in list(sys.modules):
                if name == 'agv' or name.startswith('agv.'):
                    del sys.modules[name]
            image = np.full((240, 320, 3), (0, 255, 255), dtype=np.uint8)
            image[:, 145:175, :] = 0
            black_line = np.full_like(image, 255)
            black_line[:, 145:175, :] = 0
            fake = self.enterContext(patch.object(cv2, 'VideoCapture')).return_value
            fake.read.side_effect = [(True, image)] * 13 + [(True, black_line)] * 4  # 10 warm-up frames.
            stream = io.BytesIO(camera_bundle.camera_files(ROOT) + b'NEXT\n' * 7)
            output = io.StringIO()
            namespace = {}
            with patch.object(sys, 'stdin', SimpleNamespace(buffer=stream)), redirect_stdout(output):
                exec(camera_bundle.session_reader(READER), namespace)
            self.assertIn('AGV_CAMERA temporary', output.getvalue())
            self.assertIn('AGV_TILT [null, null]', output.getvalue())
            reports = [json.loads(line.removeprefix('AGV_PATCH '))
                       for line in output.getvalue().splitlines() if line.startswith('AGV_PATCH ')]
            self.assertEqual(reports[2], {'color': 'yellow', 'line': True})
            self.assertEqual(reports[3:], [{'color': None, 'line': True}] * 4)
            fake.release.assert_called_once()
            self.assertFalse(namespace['folder'].exists())
            self.assertFalse((Path(tmp) / 'AGV').exists())

    def test_existing_team_environment_is_reused_without_servo_access(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            agv = Path(tmp) / 'AGV/agv'
            (agv / 'config').mkdir(parents=True)
            for name in ('hw.py', 'linecam.py', 'config/explore.json'):
                (agv / name).touch()
            probe = b"import sys,os\nassert sys.modules['agv.arm'] is None\nprint(os.getcwd())"
            with patch.object(Path, 'home', return_value=Path(tmp)), patch.dict(sys.modules), \
                    patch.object(sys, 'path', list(sys.path)), redirect_stdout(io.StringIO()) as output:
                exec(camera_bundle.session_reader(probe), {})
            self.assertEqual(output.getvalue().splitlines(), ['AGV_CAMERA installed', str(agv.parent)])
