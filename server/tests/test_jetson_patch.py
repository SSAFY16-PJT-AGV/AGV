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
                                             tracker, {'patch': {'on_frac': .2, 'off_frac': .06}})
        self.assertEqual(read(), {'color':'orange','line':True})
        data.patch_fracs['red'] = .29
        self.assertIsNone(read()['color'])
        data.patch_fracs = {'orange': .1}
        self.assertEqual(read()['color'], 'orange')
        data.patch_fracs = {'orange': .03}
        self.assertIsNone(read()['color'])
        data.patch_fracs = {'orange': 0.}
        self.assertEqual(read(), {'color': None, 'line': True})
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

    def test_relay_keeps_the_ssh_camera_open_during_mqtt_reconnect(self):
        colors = ('blue', 'red', 'yellow', 'green')
        data = b'AGV_READY\n' + b''.join(b'AGV_PATCH ' + json.dumps(dict(color=color, line=True)).encode('ascii') + b'\n'
                                         for color in colors)
        ssh = SimpleNamespace(stdout=io.BytesIO(data), stdin=io.BytesIO())
        client = Mock()
        client.is_connected.side_effect = [True, False, True, True]
        client.publish.side_effect = [SimpleNamespace(rc=0), SimpleNamespace(rc=4), SimpleNamespace(rc=0)]
        report = Mock()
        with patch.object(bridge.time, 'sleep'), patch.object(bridge.time, 'time', side_effect=[10, 11, 12, 13, 14]), \
                self.assertRaisesRegex(RuntimeError, 'SSH'):
            bridge.relay(ssh, client, 'physical-1', report)
        self.assertEqual(ssh.stdin.getvalue(), b'NEXT\n' * 5)
        samples = [json.loads(call.args[1]) for call in client.publish.call_args_list]
        self.assertEqual([(s['color'], s['captured_at']) for s in samples],
                         [('blue', 10), ('yellow', 12), ('green', 13)])
        self.assertEqual([call.args[0] for call in report.call_args_list],
                         ['camera-ready', 'patch', 'waiting-mqtt', 'waiting-mqtt', 'patch'])

    def test_twin_selects_only_local_tracking_endpoint(self):
        http = Mock()
        http.open.side_effect = [io.BytesIO(b'{"source":"synthetic"}'),
                                 io.BytesIO(b'{"source":"mqtt","vision":{"tracking":{"map_id":"warehouse_01"}}}')]
        with patch.object(jetson_twin, 'build_opener', return_value=http):
            self.assertEqual(jetson_twin.tracking_url(), 'ws://127.0.0.1:8788/ws/vision/n02')
