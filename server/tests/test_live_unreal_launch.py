"""Exercise native launch decisions without starting a game, SSH or real robots."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from server.tools import live_unreal
from server.tools.check_twin_assets import check_assets


class LiveRiskLaunchTests(unittest.TestCase):
    def test_risk_slot_requires_explicit_pi_mode_with_the_bundled_twin(self):
        args = ['--editor', 'UnrealEditor.exe', '--risk-slot', '02']
        project = MagicMock()
        level = project.parent.__truediv__.return_value
        level.stat.return_value.st_size = 1024
        self.enterContext(patch.dict(os.environ, {'AGV_LIVE_CONFIG': 'dispatch.json'}, clear=True))
        validate = self.enterContext(patch.object(live_unreal, 'validate_paths', return_value=(None, project, None)))
        pi = self.enterContext(patch('server.tools.pi_control.run'))
        with patch('sys.stderr'):
            for mode in ('connect', 'demo', 'logistics'):
                with self.subTest(mode=mode), self.assertRaises(SystemExit):
                    live_unreal.main(args + ['--mode', mode])
        validate.assert_not_called()
        pi.assert_not_called()
        self.assertEqual(live_unreal.main(args + ['--mode', 'pi']), 0)
        self.assertEqual(validate.call_args.args[1], live_unreal.ROOT / 'AGV-Twin/agvSimulation.uproject')
        self.assertEqual(os.environ['AGV_LIVE_CONFIG'], 'server/examples/live_two_towers.json')
        self.assertTrue(pi.call_args.kwargs['live'])
        self.assertEqual(pi.call_args.kwargs['risk_slot'], '02')


class LiveUnrealLaunchTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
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

    def test_editor_search_order_and_incomplete_installs(self):
        folder = self.project.parent
        legacy = folder / 'Program Files/Epic Games/UE_5.7'
        profile = folder / 'User Name'
        binary = 'Engine/Binaries/Win64/UnrealEditor.exe'
        local = profile / 'Epic Games/UE_5.7' / binary
        self.enterContext(patch.object(live_unreal, 'DEFAULT_UE_ROOT', legacy))
        os.environ.pop('AGV_UE_ROOT', None)
        os.environ['USERPROFILE'] = str(profile)
        (legacy / binary).mkdir(parents=True)
        local.parent.mkdir(parents=True)
        args = ['--project', str(self.project)]
        with self.assertRaises(SystemExit):
            live_unreal.main(args)
        self.launch.assert_not_called()
        local.touch()
        live_unreal.main(args)
        self.assertEqual(self.launch.call_args.args[0][0], str(local))
        (legacy / binary).rmdir()
        (legacy / binary).touch()
        live_unreal.main(args)
        self.assertEqual(self.launch.call_args.args[0][0], str(legacy / binary))

    def test_explicit_editor_then_engine_root_override_discovery(self):
        root = self.project.parent / 'custom engine'
        editor = root / 'Engine/Binaries/Win64/UnrealEditor.exe'
        editor.parent.mkdir(parents=True)
        editor.touch()
        os.environ['AGV_UE_ROOT'] = str(root)
        args = ['--project', str(self.project)]
        live_unreal.main(args)
        self.assertEqual(self.launch.call_args.args[0][0], str(editor))
        self.execute('connect')
        self.assertEqual(self.launch.call_args.args[0][0], str(self.editor))
        with self.assertRaises(SystemExit):
            live_unreal.main([*args, '--editor', str(root)])
        self.assertEqual(self.launch.call_count, 2)

    def test_demo_waits_for_broker_and_generates_one_shared_token(self):
        os.environ['AGV_TWIN_SHOW_OBSERVATIONS'] = '1'
        with patch('server.tools.live_continuous_demo.run') as demo:
            self.assertEqual(self.execute('demo', 18880), 0)
            self.launch.assert_not_called()
            self.assertTrue(demo.call_args.kwargs['unreal_auth'])
            demo.call_args.kwargs['launch_twin']()
        env = self.check_started(18880)
        self.assertNotIn('AGV_TWIN_SHOW_OBSERVATIONS', env)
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
        self.assertEqual(self.check_started(8788)['AGV_TWIN_SHOW_OBSERVATIONS'], '1')

    def test_control_status_overlay_is_opt_in_when_connecting(self):
        args = ['--editor', str(self.editor), '--project', str(self.project),
                '--mode', 'connect', '--play', '--web-port', '8790']
        live_unreal.main(args)
        self.assertNotIn('AGV_TWIN_SHOW_OBSERVATIONS', self.check_started(8790))
        live_unreal.main([*args, '--show-observations'])
        self.assertEqual(self.check_started(8790)['AGV_TWIN_SHOW_OBSERVATIONS'], '1')

    def test_independent_logistics_demo_has_no_live_credentials(self):
        with patch.object(live_unreal, 'run_logistics') as logistics:
            self.assertEqual(self.execute('logistics'), 0)
            logistics.call_args.args[2]()
        env = self.check_started(8788)
        self.assertNotIn('AGV_TWIN_SHOW_OBSERVATIONS', env)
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
