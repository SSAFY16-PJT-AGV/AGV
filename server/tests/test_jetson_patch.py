"""No devices, SSH, broker or Unreal required."""
import ast
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from server.tools import jetson_patch as bridge, jetson_reader, jetson_twin


class PassiveTests(unittest.TestCase):
    def test_integrated_release_selects_only_the_staged_second_robot(self):
        release = '910536f-ab12_345'
        args = bridge.command('unit@two.invalid', 128, release=release)
        self.assertIn('StrictHostKeyChecking=yes', args)
        self.assertNotIn('StrictHostKeyChecking=ask', args)
        self.assertEqual(args[-2], 'unit@two.invalid')
        self.assertIn('cd "$HOME/AGV-Integrated-02/' + release + '" && ', args[-1])
        self.assertIn('test "$(cat agv/config/robot_id)" = physical-2', args[-1])
        self.assertIn('AGV_ROBOT_ID', args[-1])
        self.assertIn('unset PYTHONPATH PYTHONHOME && python3 -Bu', args[-1])
        self.assertNotIn('cd "$HOME/AGV"', args[-1])
        with self.assertRaises(ValueError):
            bridge.command('unit@two.invalid', 128, release=release, session=True)
        for bad in ('', '../' + release, '/tmp/' + release, release + '/other', release + '"',
                    release + '\n', '910536f-abc', 'zzz536f-ab12_345', release + '; true'):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                bridge.command('unit@two.invalid', 128, release=bad)

    def test_integrated_launcher_requires_verified_slot_two_without_session(self):
        from field02 import probe

        script = (bridge.ROOT / '08-OBSERVE-INTEGRATED-02.cmd').read_text('utf8')
        self.assertIn('-m server.tools.jetson_patch --slot 02 --integrated-02', script)
        settings = dict(AGV_JETSON_02='physical-2', JETSON_02_SSH_TARGET='unit@two.invalid')
        report = dict(robot='physical-2', revision='910536f', path='910536f-ab12_345',
                      imports={'ok': True}, drive={'ok': True}, grip={'ok': True})
        self.enterContext(patch.object(bridge, 'dotenv_values', return_value=settings))
        self.enterContext(patch.object(probe, 'dotenv_values', return_value=settings))
        state = self.enterContext(patch.object(probe, 'STATE'))
        read = (state / 'release.json').read_text
        self.enterContext(patch('sys.stderr', io.StringIO()))
        self.enterContext(patch('sys.stdout', io.StringIO()))
        # Stop at the command boundary, before console input, MQTT, SSH or log writes.
        command = self.enterContext(patch.object(bridge, 'command', side_effect=RuntimeError('command ready')))
        for flags in ([], ['--slot', '01'], ['--slot', '02', '--session']):
            with self.subTest(flags=flags), self.assertRaises(SystemExit):
                bridge.main(['--integrated-02', *flags])
        read.assert_not_called()
        argv = ['--slot', '02', '--integrated-02']
        for bad in (None, dict(report, robot='physical-1'), dict(report, drive={'ok': False}),
                    dict(report, imports=None), dict(report, path=''), {k:v for k,v in report.items() if k != 'path'}):
            read.return_value = json.dumps(bad)
            with self.subTest(report=bad), self.assertRaises(SystemExit):
                bridge.main(argv)
        command.assert_not_called()
        read.return_value = json.dumps(report)
        with self.assertRaisesRegex(RuntimeError, 'command ready'):
            bridge.main(argv)
        command.assert_called_once_with('unit@two.invalid', len(Path(jetson_reader.__file__).read_bytes()),
                                        session=False, release=report['path'])

    def test_only_camera_reader_sent_and_compatible_with_python36(self):
        code = Path(jetson_reader.__file__).read_text('utf8')
        tree = ast.parse(code, feature_version=(3, 6))
        args = bridge.command('test@unit.invalid', len(code))
        self.assertIn('StrictHostKeyChecking=ask', args)
        self.assertNotIn('-R', args)
        self.assertNotIn('-L', args)
        self.assertIn('python3 -Bu', args[-1])
        imports = {(n.module, item.name) for n in ast.walk(tree)
                   if isinstance(n, ast.ImportFrom) and n.module in ('agv.hw', 'agv.arm')
                   for item in n.names}
        self.assertEqual(imports, {('agv.hw','open_camera'), ('agv.arm','read_pose')})
        for bad in ['-oBad@x', 'a@b && echo other', 'a@b:22', 'no-user']:
            with self.assertRaises(ValueError):
                bridge.command(bad, 80)

    def test_ambiguity_and_line_detection(self):
        tracker = Mock(active='orange')
        data = SimpleNamespace(rows=[(10, [15])], ctrl_idx=0, patch_fracs={'orange': .7})
        def read():
            return jetson_reader.read_patch(None, lambda img, cfg: data,
                                             tracker, {'patch': {'on_frac': .2}})
        self.assertEqual(read(), {'color':'orange','line':True})
        data.patch_fracs['red'] = .29
        self.assertIsNone(read()['color'])
        tracker.active = None
        data.rows = [(10, [])]
        self.assertEqual(read(), {'color':None,'line':False})

    def test_typed_metadata_only(self):
        for invalid in (b'null', b'{"color":"orange","line":1}',
                        b'{"color":"purple","line":false,"image":"xyz"}',
                        b'{"color":"cyan","line":true}'):
            with self.assertRaises(ValueError):
                bridge.decode(invalid, 123)

    def test_camera_tilt_is_diagnostic_only(self):
        observe = Mock()
        pipe = io.BytesIO(b'AGV_TILT [81, null]\nAGV_TILT ["bad", 45]\nAGV_READY\n')
        bridge.receive(pipe, b'AGV_READY', observe)
        observe.assert_called_once_with([81, None])

    def test_relay_writes_only_observation_not_a_robot_state(self):
        reader = io.BytesIO(b'GStreamer warning\nAGV_READY\nAGV_PATCH {"color":"blue","line":true}\n')
        ssh = SimpleNamespace(stdout=reader, stdin=io.BytesIO())
        mqtt = Mock()
        mqtt.publish.return_value.rc = 0
        with patch('time.sleep'), patch('time.time', return_value=10), self.assertRaises(RuntimeError):
            bridge.relay(ssh, mqtt, 'physical-1', Mock())
        args, options = mqtt.publish.call_args
        mqtt.publish.assert_called_once()
        self.assertEqual(args[0], 'vision/jetson/physical-1/patch')
        self.assertEqual(json.loads(args[1]), dict(color='blue', line=True,
                                                map_id='mat_ssafy_v3@v0', captured_at=10))
        self.assertEqual(options, dict(qos=0, retain=False))

    def test_twin_selects_only_local_tracking_endpoint(self):
        http = Mock()
        http.open.side_effect = [io.BytesIO(b'{"source":"synthetic"}'),
                                 io.BytesIO(b'{"source":"mqtt","vision":{"tracking":{"map_id":"warehouse_01"}}}')]
        with patch.object(jetson_twin, 'build_opener', return_value=http):
            self.assertEqual(jetson_twin.tracking_url(), 'ws://127.0.0.1:8788/ws/vision/n02')
