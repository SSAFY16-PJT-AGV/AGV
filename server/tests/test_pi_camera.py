"""Check camera selection and SSH packaging without touching any hardware."""
import io
import shlex
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from server.tools.pi_camera import MODULES, REMOTE, bundle, command
from vision.n02_camera import camera_device
from vision import pi_runtime


class DirectCameraTests(unittest.TestCase):
    def test_no_install_without_opt_in(self):
        with patch.object(pi_runtime, 'usable', return_value=False), \
                patch.object(pi_runtime.subprocess, 'run') as run:
            with self.assertRaises(SystemExit):
                pi_runtime.choose_python()
            run.assert_not_called()

    def test_setup_reuses_existing_packages(self):
        with patch.object(pi_runtime, 'usable', side_effect=lambda p: str(p).replace(chr(92), '/') == '/usr/bin/python3'), \
                patch.object(pi_runtime.subprocess, 'run') as run:
            self.assertEqual(pi_runtime.choose_python(True), Path('/usr/bin/python3'))
            run.assert_not_called()

    def test_install_requires_venv_and_binary_wheels(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp)), \
                patch.object(pi_runtime.subprocess, 'run') as run, \
                patch.object(pi_runtime, 'usable', side_effect=lambda p: run.call_count == 2):
            result = pi_runtime.choose_python(True, lambda: ['numpy.whl', 'opencv.whl'])
            args = run.call_args_list[1][0][0]
            self.assertEqual(str(result), args[0])
            self.assertIn('--require-virtualenv', args)
            self.assertIn('--only-binary=:all:', args)
            self.assertIn('--no-index', args)
            self.assertEqual(args[-2:], ['numpy.whl', 'opencv.whl'])
            self.assertIn('n02-camera', result.parts)

    def test_clock_uses_fastest_round_trip(self):
        local = iter([10, 10.4, 12, 12.1, 16, 19])
        remote = iter([200, 212.05, 220])
        self.assertAlmostEqual(pi_runtime.clock_base(remote.__next__, local.__next__), 200)
        with self.assertRaises(RuntimeError):
            pi_runtime.clock_base(lambda: 123, iter(range(6)).__next__)

    def test_wheel_boundaries_and_integrity(self):
        import hashlib
        from vision import pi_wheels
        test_wheels = {k: (len(v), hashlib.sha256(v).hexdigest())
                       for k, v in [('a.whl', b'abc'), ('b.whl', b'xyz')]}
        with patch.object(pi_wheels, 'WHEELS', test_wheels):
            with tempfile.TemporaryDirectory() as tmp:
                source = io.BytesIO(b'abcxyzrest')
                paths = pi_runtime.read_wheels(tmp, source)
                self.assertEqual([p.read_bytes() for p in paths], [b'abc', b'xyz'])
                self.assertEqual(source.read(), b'rest')
            for data in [b'abcxy', b'abcxxz']:
                with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                    pi_runtime.read_wheels(tmp, io.BytesIO(data))

    def test_only_one_c270_capture_node(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def device(n, name, index):
                path = root / ('video%d' % n)
                path.mkdir()
                (path / 'name').write_text(name)
                (path / 'index').write_text(str(index))
            device(0, 'USB camera', 0)
            device(3, 'HD Webcam C270', 1)
            with self.assertRaises(RuntimeError):
                camera_device(root)
            device(2, 'HD Webcam C270', 0)
            self.assertEqual(camera_device(root), '/dev/video2')
            device(4, 'UVC Camera (046d:0825)', 0)
            with self.assertRaises(RuntimeError):
                camera_device(root)

    def test_package_and_remote_runner(self):
        content = bundle()
        with ZipFile(io.BytesIO(content)) as z:
            self.assertEqual(set(z.namelist()), set(MODULES) | {
                'agv/__init__.py', 'agv/perception/__init__.py', 'vision/__init__.py', '__main__.py'})
            for name in z.namelist():
                compile(z.read(name), name, 'exec')
        compile(REMOTE, 'pi', 'exec')
        args = command(dict(PI_SSH_TARGET='pi@unit.test', PI_MQTT_PORT='1883'), len(content))
        self.assertIn('StrictHostKeyChecking=yes', args)
        self.assertEqual(args[-2], 'pi@unit.test')
        self.assertTrue(args[-1].endswith(' %d 1883' % len(content)))
        with self.assertRaises(ValueError):
            command(dict(PI_SSH_TARGET='pi@host', PI_MQTT_PORT='1883 && bad'), len(content))

    def test_ssh_bundle_reference_and_inventory_options(self):
        settings = dict(PI_SSH_TARGET='pi@unit.test', PI_MQTT_PORT='1883',
                        PI_INVENTORY_CONFIG='/home/pi/calibration/n02 stock.json', PI_CAMERA_DEVICE='/dev/video2')
        inventory = command(settings, 128)[-1]
        self.assertIn("--inventory-config '/home/pi/calibration/n02 stock.json'", inventory)
        self.assertIn('--device /dev/video2', inventory)
        reference = command(settings, 128, reference_out='/home/pi/calibration/empty.png')[-1]
        self.assertTrue(reference.endswith('--reference-out /home/pi/calibration/empty.png'))
        self.assertNotIn("--inventory-config '/home/pi/calibration/n02 stock.json'", reference)
        with self.assertRaises(ValueError):
            command(settings, 128, reference_out='empty.png')

    def test_products_omits_configured_inventory_only_for_this_launch(self):
        settings = dict(PI_SSH_TARGET='pi@unit.test', PI_MQTT_PORT='1883',
                        PI_INVENTORY_CONFIG='/home/pi/n02.json', PI_CAMERA_DEVICE='/dev/video2')
        args = shlex.split(command(settings, 128, products=True)[-1])
        self.assertEqual(args[4:], ['128', '1883', '--products', '--device', '/dev/video2'])
        self.assertIn('--inventory-config', shlex.split(command(settings, 128)[-1]))
        with self.assertRaises(ValueError):
            command(settings, 128, reference_out='/home/pi/empty.png', products=True)
