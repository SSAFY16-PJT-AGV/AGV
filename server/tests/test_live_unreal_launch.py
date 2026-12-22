"""Exercise native launch decisions without starting a game, SSH or real robots."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from server.tools import live_unreal
from server.tools.check_twin_assets import check_assets


class LiveUnrealLaunchTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.editor = root / 'UnrealEditor.exe'
        self.project = root / 'agvSimulation.uproject'
        self.editor.touch()
        self.project.touch()
        self.level = root / 'Content/AGV/NewMap.umap'
        self.level.parent.mkdir(parents=True)
        self.level.write_bytes(b'x' * 1024)
        self.enterContext(patch.dict(os.environ, dict(MQTT_PASSWORD='broker-only',
            AGV_OBSERVATION_API_TOKEN='O'*32, AGV_TWIN_UNREAL_TOKEN='T'*32)))
        self.launch = self.enterContext(patch.object(live_unreal.subprocess, 'Popen'))

    def execute(self, mode, port=8788):
        return live_unreal.main(['--editor', str(self.editor), '--project', str(self.project),
                                 '--web-port', str(port), '--mode', mode])

    def check_started(self, port):
        args, kw = self.launch.call_args
        self.assertEqual(args[0][:4], [str(self.editor), str(self.project), '/Game/AGV/NewMap', '-game'])
        self.assertEqual(kw['env']['AGV_TWIN_URL'], f'ws://127.0.0.1:{port}/ws/digital-twin')
        self.assertEqual(kw['env']['AGV_TWIN_LIVE_INVENTORY'], '1')
        self.assertNotIn('MQTT_PASSWORD', kw['env'])
        return kw['env']

    def test_demo_waits_for_broker_and_generates_one_shared_token(self):
        with patch('server.tools.live_continuous_demo.run') as demo:
            self.assertEqual(self.execute('demo', 18880), 0)
            self.launch.assert_not_called()
            self.assertTrue(demo.call_args.kwargs['unreal_auth'])
            demo.call_args.kwargs['launch_twin']()
        env = self.check_started(18880)
        self.assertNotIn('AGV_OBSERVATION_API_TOKEN', env)
        self.assertNotEqual(env['AGV_TWIN_UNREAL_TOKEN'], 'T'*32)
        self.assertEqual(env['AGV_TWIN_UNREAL_TOKEN'], os.environ['AGV_TWIN_UNREAL_TOKEN'])

    def test_pi_uses_monitor_only_config_and_waits_for_tunnel(self):
        os.environ['AGV_LIVE_CONFIG'] = 'unsafe-old-config.json'
        with patch('server.tools.pi_control.run') as pi:
            self.assertEqual(self.execute('pi'), 0)
            self.launch.assert_not_called()
            self.assertTrue(pi.call_args.kwargs['live'])
            self.assertEqual(os.environ['AGV_LIVE_CONFIG'], 'server/examples/live_two_towers.json')
            pi.call_args.kwargs['on_ready']()
        self.assertEqual(self.check_started(8788)['AGV_OBSERVATION_API_TOKEN'], 'O'*32)

    def test_independent_logistics_demo_has_no_live_credentials(self):
        with patch.object(live_unreal, 'run_logistics') as logistics:
            self.assertEqual(self.execute('logistics'), 0)
            logistics.call_args.args[2]()
        env = self.check_started(8788)
        self.assertNotIn('AGV_TWIN_UNREAL_TOKEN', env)
        self.assertNotIn('AGV_OBSERVATION_API_TOKEN', env)

    def test_lfs_pointer_prevents_start(self):
        self.level.write_text('version https://git-lfs.github.com/spec/v1')
        with self.assertRaises(SystemExit):
            self.execute('demo')
        self.launch.assert_not_called()

    def test_setup_rejects_incomplete_world_partition(self):
        with self.assertRaisesRegex(ValueError, '__ExternalActors__ incomplete'):
            check_assets(self.project.parent)

    def test_setup_rejects_missing_level(self):
        with self.assertRaisesRegex(ValueError, 'NewMap.umap missing'):
            check_assets(self.project.parent / 'missing')
