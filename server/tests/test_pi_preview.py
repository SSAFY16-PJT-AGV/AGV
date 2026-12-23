"""One-click product counts and private JPEGs, with no camera, SSH or display."""
import io
import json
from pathlib import Path
import shlex
import sys
import unittest
from unittest.mock import MagicMock, Mock, mock_open, patch
from zipfile import ZipFile

from server.n02_vision import parse
from server.tools import pi_camera
from vision import n02_camera, pi_runtime
from vision.test_n02_camera import cv2, np, synthetic_frame


SETTINGS = dict(PI_SSH_TARGET='unit@pi.invalid', PI_MQTT_PORT='1883', PI_CAMERA_DEVICE='/dev/video2',
                PI_INVENTORY_CONFIG='/home/pi/real-shelf.json')


class PreviewCommandTests(unittest.TestCase):
    def test_browser_camera_label_is_accepted_only_for_preview_and_without_ambiguity(self):
        def device(name, label):
            node = MagicMock()
            node.name = name
            node.__truediv__.side_effect = lambda key: Mock(read_text=Mock(return_value=label if key == 'name' else '0'))
            return node

        root = Mock()
        root.glob.return_value = [device('video1', 'HD Webcam C720')]
        with self.assertRaises(RuntimeError):
            n02_camera.camera_device(root)
        self.assertEqual(n02_camera.camera_device(root, preview=True), '/dev/video1')
        root.glob.return_value.append(device('video2', 'C270'))
        with self.assertRaises(RuntimeError):
            n02_camera.camera_device(root, preview=True)

    def test_launcher_and_bundle_use_this_checkout_without_another_tunnel(self):
        script = (pi_camera.ROOT / '02-PI-PREVIEW.cmd').read_text('utf8')
        self.assertIn('-m server.tools.pi_camera --products --preview', script)
        self.assertNotIn('..\\', script)
        payload = pi_camera.bundle()
        with ZipFile(io.BytesIO(payload)) as package:
            self.assertEqual(package.read('vision/n02_camera.py'),
                             (pi_camera.ROOT / 'vision/n02_camera.py').read_bytes())
            self.assertNotIn('server/tools/pi_preview.py', package.namelist())
        ssh = pi_camera.command(SETTINGS, len(payload), products=True, preview=True)
        self.assertEqual(ssh[-2], SETTINGS['PI_SSH_TARGET'])
        self.assertIn('ClearAllForwardings=yes', ssh)
        self.assertFalse({'-L', '-R', '-D'} & set(ssh))
        argv = shlex.split(ssh[-1])
        self.assertEqual(argv[4:], [str(len(payload)), '1883', '--products', '--preview', '--device', '/dev/video2'])
        self.assertNotIn('--inventory-config', argv)
        self.assertNotIn('--preview', shlex.split(pi_camera.command(SETTINGS, 512, products=True)[-1]))

    def test_remote_wrapper_passes_flags_to_the_same_publisher(self):
        self.enterContext(patch.object(sys, 'path', list(sys.path)))
        self.enterContext(patch.object(sys, 'argv', ['-c', '3', '1883', '--products', '--preview',
                                                    '--device', '/dev/video2']))
        self.enterContext(patch.object(sys, 'stdin', Mock(buffer=io.BytesIO(b'zip'))))
        self.enterContext(patch.object(sys, 'stdout', io.StringIO()))
        self.enterContext(patch('shutil.which', return_value='mosquitto_pub'))
        folder = self.enterContext(patch('tempfile.TemporaryDirectory'))
        folder.return_value.__enter__.return_value = '/fake'
        self.enterContext(patch.object(Path, 'write_bytes'))
        self.enterContext(patch.object(pi_runtime, 'choose_python', return_value='python3'))
        self.enterContext(patch.object(pi_runtime, 'clock_base', return_value=100))
        call = self.enterContext(patch('subprocess.call', return_value=0))
        with self.assertRaises(SystemExit) as exit_code:
            exec(pi_camera.REMOTE, {})
        self.assertEqual(exit_code.exception.code, 0)
        call.assert_called_once()
        args = call.call_args.args[0]
        self.assertEqual(args[4:], ['--device', '/dev/video2', '--start', '--mqtt-port', '1883',
                                    '--clock-base', '100', '--products', '--preview', '--mqtt-host', '127.0.0.1'])

    def test_preview_cannot_install_save_a_reference_or_publish_inventory(self):
        with patch('sys.stderr', new=io.StringIO()), patch.object(pi_camera.subprocess, 'Popen') as popen:
            for flags in ([], ['--reference-out', '/tmp/empty.png'], ['--products', '--setup']):
                with self.assertRaises(SystemExit):
                    pi_camera.main(['--preview', *flags])
            for flags in (['--start'], ['--start', '--products', '--inventory-config', 'shelf.json'],
                          ['--reference-out', 'empty.png', '--products']):
                with self.assertRaises(SystemExit):
                    n02_camera.main(['--preview', *flags])
            popen.assert_not_called()


@unittest.skipIf(np is None, 'requires NumPy and OpenCV')
class PreviewTests(unittest.TestCase):
    def setUp(self):
        from server.tools import pi_preview
        self.preview = pi_preview
        self.tk = self.enterContext(patch.object(pi_preview, 'tk'))
        self.tk.TclError = RuntimeError
        self.enterContext(patch.object(cv2, 'VideoCapture', side_effect=AssertionError('no physical camera')))

    def test_shared_detection_and_preview_cadence_do_not_change_product_publications(self):
        camera = Mock()
        camera.grab.side_effect = [True, True, True, True, False]
        frame = synthetic_frame()
        original = frame.copy()
        camera.retrieve.return_value = True, frame
        output = io.TextIOWrapper(io.BytesIO(), encoding='utf8', write_through=True)
        sent, shelves = [], []
        with patch('sys.stdout', output), patch.object(n02_camera.time, 'monotonic',
                side_effect=[0., 0., 0., .2, .55, 1.1, 1.1]), self.assertRaisesRegex(RuntimeError, 'frame unavailable'):
            n02_camera.capture(camera, sent.append, clock=lambda: 100., products=True, preview=True,
                               send_shelves=shelves.append)
        self.assertTrue(np.array_equal(frame, original))
        self.assertEqual(camera.retrieve.call_count, 3)
        lines = output.buffer.getvalue().splitlines()
        pictures = [line for line in lines if line.startswith(self.preview.PREFIX)]
        self.assertEqual((len(pictures), len(sent), len(shelves)), (3, 2, 2))
        for payload, shelf in zip(sent, shelves):
            self.assertNotIn(self.preview.PREFIX, payload)
            raw = json.loads(payload)
            self.assertEqual(sorted(m['id'] for m in raw['markers']), [30, 31, 32, 33])
            self.assertEqual(json.loads(shelf), dict(online=True, captured_at=raw['captured_at'],
                                                     ids=[5, 5, 6, 7, 8, 13]))
            data = parse(raw)
            self.assertEqual((data['mode'], data['counts'], data['slots']), ('products', [1]*4, ['unknown']*4))
        plain = list(self.preview.preview_lines(io.BytesIO(output.buffer.getvalue())))
        self.assertEqual(len(plain), 2)
        self.assertIn('우유 30    1개', self.preview.product_counts(plain[0]))
        self.assertIn('N02 [5×2, 6, 7, 8]', self.preview.shelf_counts(plain[0]))
        self.assertIn('N04 [13]', self.preview.shelf_counts(plain[0]))
        self.assertEqual(self.tk.PhotoImage.call_count, 3)
        self.tk.Tk.return_value.destroy.assert_called_once()

    def test_all_six_shelves_and_four_products_are_annotated_from_one_frame(self):
        from agv.perception.aruco import DICT_4X4_50, detect
        image = np.full((720, 1280, 3), 255, np.uint8)
        for i, mid in enumerate([*range(1, 25), 30, 31, 32, 33, 29]):
            tile = np.zeros((6, 6), np.uint8)
            bits = [int(bit) for bit in format(DICT_4X4_50[mid], '016b')]
            tile[1:5, 1:5] = np.reshape(bits, (4, 4)) * 255
            x, y = 32 + i % 8 * 158, 38 + i // 8 * 175
            image[y:y+96, x:x+96] = cv2.resize(tile, (96, 96), interpolation=cv2.INTER_NEAREST)[:, :, None]
        camera = Mock()
        camera.grab.side_effect = [True, False]
        camera.retrieve.return_value = True, image
        output = io.TextIOWrapper(io.BytesIO(), encoding='utf8', write_through=True)
        sent = []
        with patch('sys.stdout', output), patch.object(cv2, 'putText', wraps=cv2.putText) as draw, \
                patch.object(n02_camera.time, 'monotonic', return_value=0.), \
                patch('agv.perception.aruco.detect', wraps=detect) as detector, \
                self.assertRaisesRegex(RuntimeError, 'frame unavailable'):
            n02_camera.capture(camera, lambda data: sent.append(json.loads(data)), products=True, preview=True,
                               send_shelves=lambda data: sent.append(json.loads(data)))
        detector.assert_called_once()
        product, shelf = sent
        self.assertEqual(shelf, dict(online=True, captured_at=product['captured_at'], ids=list(range(1, 25))))
        self.assertEqual(parse(product)['counts'], [1, 1, 1, 1])
        labels = [call.args[1] for call in draw.call_args_list]
        self.assertCountEqual(labels, ['N%02d ID %d' % ((mid-1)//4+1, mid) for mid in range(1, 25)] +
                                      ['ID %d' % mid for mid in range(30, 34)])
        summary = self.preview.shelf_counts(output.buffer.getvalue().splitlines()[-1])
        self.assertIn('선반 6곳', summary)
        self.assertIn('N06 [21, 22, 23, 24]', summary)

    def test_main_publishes_products_then_slots_and_clears_both_without_inventory(self):
        messages = []

        def sender(port, *, topic='vision/markers/N02', **unused):
            return lambda data: messages.append((topic, json.loads(data)))

        camera = Mock()
        camera.grab.side_effect = [True, False]
        camera.retrieve.return_value = True, synthetic_frame()
        output = io.TextIOWrapper(io.BytesIO(), encoding='utf8', write_through=True)
        with patch('sys.stdout', output), patch.object(n02_camera, 'make_sender', side_effect=sender), \
                patch.object(n02_camera.time, 'monotonic', return_value=0.), \
                patch.object(n02_camera, 'camera_lock'), patch.object(cv2, 'VideoCapture', return_value=camera), \
                self.assertRaisesRegex(RuntimeError, 'frame unavailable'):
            n02_camera.main(['--start', '--products', '--preview', '--camera-index', '0'])
        camera.release.assert_called_once()
        self.assertEqual([name for name, _ in messages], ['vision/markers/N02', 'vision/markers/N02/shelves']*2)
        for i, expected in ((0, True), (2, False)):
            product, shelf = messages[i][1], messages[i+1][1]
            self.assertEqual(product['captured_at'], shelf['captured_at'])
            self.assertIs(product['online'], expected)
            self.assertIs(shelf['online'], expected)
        self.assertEqual(messages[-1][1]['ids'], [])

    def test_shelf_observation_never_invents_a_slot_or_truncates_duplicates(self):
        frame = dict(online=True, captured_at=12.)
        self.assertEqual(n02_camera.shelf_observation([], frame), dict(frame, ids=[]))
        self.assertEqual(n02_camera.shelf_observation([Mock(id=1)] * 65, frame),
                         dict(online=False, captured_at=12., ids=[]))
        self.assertEqual(self.preview.shelf_counts(b'N02 | published | shelf_ids - | counts 0 0 0 0'), '선반 마커 0개')
        self.assertIsNone(self.preview.shelf_counts(b'N02 | stale | shelf_ids 1 2 | counts 0 0 0 0'))
        self.assertIsNone(self.preview.shelf_counts(b'N02 | published | shelf_ids 25 | counts 0 0 0 0'))

    def test_shelf_publish_failure_does_not_interrupt_product_counts(self):
        camera = Mock()
        camera.grab.side_effect = [True, True, False]
        camera.retrieve.return_value = True, synthetic_frame()
        sent = []
        denied = Mock(side_effect=OSError('shelf topic unavailable'))
        with patch('sys.stdout', io.StringIO()), patch.object(n02_camera, 'preview_frame'), \
                patch.object(n02_camera.time, 'monotonic', side_effect=[0., 0., 0., 1.1, 1.1]), \
                self.assertRaisesRegex(RuntimeError, 'frame unavailable'):
            n02_camera.capture(camera, sent.append, clock=lambda: 100., products=True, preview=True,
                               send_shelves=denied)
        self.assertEqual(denied.call_count, 2)
        self.assertEqual([parse(json.loads(msg))['counts'] for msg in sent], [[1]*4, [1]*4])

    def test_letterbox_and_invalid_frames(self):
        output = io.TextIOWrapper(io.BytesIO(), encoding='utf8', write_through=True)
        with patch('sys.stdout', output):
            n02_camera.preview_frame(np.full((480, 640, 3), 200, np.uint8), [])
        encoded = output.buffer.getvalue()[len(self.preview.PREFIX):].strip()
        data = self.preview.preview_data(encoded)
        self.assertTrue(data.startswith(b'P6\n800 450\n255\n'))
        self.assertEqual(len(data.split(b'\n', 3)[3]), 800*450*3)
        for invalid in (b'text', b'/9j/invalid', b'/9j/' + b'0' * self.preview.MAX_LINE):
            with self.assertRaises(ValueError):
                self.preview.preview_data(invalid)
        with self.assertRaises(ValueError):
            list(self.preview.preview_lines(io.BytesIO(b'N02 PREVIEW partial')))

    def test_close_requests_camera_stop_and_releases_the_window(self):
        output = io.TextIOWrapper(io.BytesIO(), encoding='utf8', write_through=True)
        with patch('sys.stdout', output):
            n02_camera.preview_frame(synthetic_frame(), [])
        window = self.tk.Tk.return_value
        window.update.side_effect = lambda: window.protocol.call_args.args[1]()
        with self.assertRaises(KeyboardInterrupt):
            list(self.preview.preview_lines(io.BytesIO(output.buffer.getvalue())))
        window.destroy.assert_called_once()

    def test_camera_session_keeps_clock_handshake_and_never_prints_image_bytes(self):
        payload = io.TextIOWrapper(io.BytesIO(), encoding='utf8', write_through=True)
        with patch('sys.stdout', payload):
            n02_camera.preview_frame(synthetic_frame(), [])
        output = self.enterContext(patch('sys.stdout', new=io.StringIO()))
        self.enterContext(patch.object(pi_camera, 'bundle', return_value=b'zip'))
        self.enterContext(patch.object(pi_camera, 'dotenv_values', return_value=SETTINGS))
        self.enterContext(patch.object(pi_camera, 'ROOT', MagicMock()))
        self.enterContext(patch('builtins.open', mock_open(read_data='\n')))
        self.enterContext(patch('builtins.input', return_value=''))
        popen = self.enterContext(patch.object(pi_camera.subprocess, 'Popen'))
        ssh = popen.return_value.__enter__.return_value
        ssh.wait.return_value = 0
        ssh.stdout = io.BytesIO(b'N02 REQUEST TIME\n' * 3 + payload.buffer.getvalue() +
                                b'N02 1280x720 | published | 3 markers | counts 2 0 1 0\n')
        self.assertEqual(pi_camera.main(['--products', '--preview']), 0)
        popen.assert_called_once()
        self.assertEqual(ssh.stdin.write.call_count, 4)
        self.assertEqual(ssh.stdin.write.call_args_list[0].args, (b'zip',))
        ssh.stdin.close.assert_called_once()
        self.assertNotIn('N02 PREVIEW', output.getvalue())
        self.assertIn('counts 2 0 1 0', output.getvalue())
