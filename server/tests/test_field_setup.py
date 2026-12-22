"""Fresh installs, offline restarts and simulated Unreal preparation only."""
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import venv

from server.tools import field_setup as setup
from server.tools import live_unreal


class FieldSetupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(setup, 'ROOT', self.root))
        self.run = self.enterContext(patch.object(subprocess, 'run'))
        self.run.return_value.returncode = 0

    def test_base_installs_once_then_uses_local_packages_only(self):
        self.enterContext(patch.object(sys, 'version_info', (3, 12)))
        (self.root / 'server').mkdir()
        requirements = self.root / 'server/requirements.txt'
        requirements.write_text('fastapi==0.162.0\n', encoding='utf-8')
        with patch.object(setup, '_pip') as install:
            with patch.object(metadata, 'version', side_effect=metadata.PackageNotFoundError):
                setup.ensure_base()
            install.assert_called_once_with('-r', str(requirements), *setup.VISION)
            versions = dict(pin.split('==') for pin in setup.VISION)
            versions['fastapi'] = '0.162.0'
            with patch.object(metadata, 'version', side_effect=versions.__getitem__):
                setup.ensure_base()
            install.assert_called_once()
        self.run.assert_not_called()

    def test_install_cannot_modify_an_unrelated_python(self):
        with self.assertRaisesRegex(RuntimeError, 'AGV.cmd'):
            setup._pip('package')
        self.run.assert_not_called()

    def test_demo_is_separate_and_repeatable_offline(self):
        target = self.root / '.venv/broker-deps'
        with patch.object(setup, '_pip') as install:
            setup.ensure_demo()
            install.assert_called_once_with('--upgrade', '--target', str(target), 'amqtt==0.11.3')
            (target / 'amqtt').mkdir(parents=True)
            (target / 'amqtt/broker.py').touch()
            info = target / 'amqtt-0.11.3.dist-info'
            info.mkdir()
            (info / 'METADATA').write_text('Name: amqtt\nVersion: 0.11.3\n', encoding='ascii')
            setup.ensure_demo()
            install.assert_called_once()

    def project(self):
        self.twin = self.root / 'AGV-Twin'
        self.project_file = self.twin / 'agvSimulation.uproject'
        self.dll = self.twin / 'Binaries/Win64/UnrealEditor-agvSimulation.dll'
        self.stamp = self.dll.with_name('AGV-build.json')
        self.engine = self.root / 'Epic Games/UE_5.7/Engine'
        editor = self.engine / 'Binaries/Win64/UnrealEditor.exe'
        self.build = self.engine / 'Build/BatchFiles/Build.bat'
        for path in (self.twin / 'Source/agvSimulation/Private/AGVLocalEndpoint.h',
                     self.project_file, editor):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.dll.parent.mkdir(parents=True)
        self.enterContext(patch.object(live_unreal, '_default_editor', return_value=editor))

    def test_unreal_checks_assets_even_with_existing_dll(self):
        self.project()
        self.dll.touch()
        inputs = setup._build_inputs(self.project_file, self.engine)
        self.stamp.write_text(json.dumps(setup._build_stamp(inputs, self.dll)), encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'git lfs pull'):
            setup.ensure_unreal()
        with patch.object(setup, 'check_assets') as check:
            setup.ensure_unreal()
            check.assert_called_once_with(self.twin)
        self.run.assert_not_called()

    def test_unreal_builds_until_success_then_reuses_verified_module(self):
        self.project()
        self.build.parent.mkdir(parents=True)
        self.build.touch()
        with patch.object(setup, 'check_assets'):
            with self.assertRaisesRegex(RuntimeError, 'Visual Studio'):
                setup.ensure_unreal()
            self.run.assert_called_once_with(
                [str(self.build), 'agvSimulationEditor', 'Win64', 'Development',
                 f'-Project={self.project_file}', '-WaitMutex', '-NoXGE', '-NoUBA',
                 '-NoFASTBuild', '-NoSNDBS', '-MaxParallelActions=4'], cwd=self.twin)
            self.dll.touch()
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 2)
            self.assertTrue(self.stamp.is_file())
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 2)

    def test_unreal_rebuilds_on_source_removal_engine_change_or_replaced_module(self):
        self.project()
        self.build.parent.mkdir(parents=True)
        self.build.touch()
        # An old DLL without a successful-build stamp is not trusted.
        self.dll.touch()
        with patch.object(setup, 'check_assets'):
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 1)
            source = self.twin / 'Source/agvSimulation/Private/Added.cpp'
            source.write_text('void Test() {}', encoding='utf-8')
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 2)
            source.unlink()
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 3)
            (self.engine / 'Build/Build.version').write_text(
                json.dumps(dict(MajorVersion=5, MinorVersion=7, PatchVersion=4)), encoding='utf-8')
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 4)
            self.dll.write_bytes(b'replaced editor module')
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 5)
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 5)

    def test_unreal_failed_refresh_invalidates_existing_success_stamp(self):
        self.project()
        self.build.parent.mkdir(parents=True)
        self.build.touch()
        self.dll.touch()
        with patch.object(setup, 'check_assets'):
            setup.ensure_unreal()
            self.run.return_value.returncode = 1
            with self.assertRaisesRegex(RuntimeError, 'Visual Studio'):
                setup.ensure_unreal(refresh=True)
            self.assertFalse(self.stamp.exists())
            self.run.return_value.returncode = 0
            setup.ensure_unreal()
            self.assertEqual(self.run.call_count, 3)

    def test_unreal_rejects_wrong_engine(self):
        self.project()
        self.build.parent.mkdir(parents=True)
        (self.engine / 'Build/Build.version').write_text(
            json.dumps(dict(MajorVersion=5, MinorVersion=6)), encoding='utf-8')
        with patch.object(setup, 'check_assets'), self.assertRaisesRegex(RuntimeError, '5.7'):
            setup.ensure_unreal()
        self.run.assert_not_called()

    @unittest.skipUnless(sys.platform == 'win32', 'Windows junction')
    def test_korean_build_path_removed_on_failure_without_touching_original(self):
        project = self.root / '관제 모듈/agvSimulation.uproject'
        project.parent.mkdir()
        project.write_bytes(b'project')
        with self.assertRaisesRegex(RuntimeError, 'stopped'):
            with setup._build_project(project) as short:
                self.assertTrue(str(short).isascii())
                self.assertTrue(short.samefile(project))
                raise RuntimeError('stopped')
        self.assertFalse(short.parent.exists())
        self.assertEqual(project.read_bytes(), b'project')


@unittest.skipUnless(os.name == 'nt', 'Windows launcher')
class LauncherTests(unittest.TestCase):
    def test_existing_venv_forwards_arguments_without_bootstrap(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / 'AGV 관제'
            tools = root / 'server/tools'
            tools.mkdir(parents=True)
            shutil.copy2(setup.ROOT / 'AGV.cmd', root)
            venv.EnvBuilder(with_pip=False).create(root / '.venv')
            (tools / 'field_setup.py').write_text('print("setup")', encoding='ascii')
            (tools / 'field_session.py').write_text('import sys; print(sys.argv[1:])', encoding='ascii')
            result = subprocess.run(['cmd.exe', '/d', '/c', 'AGV.cmd', '--check', 'abc def'],
                                    cwd=root, env=dict(os.environ, AGV_PYTHON='missing-python.exe'),
                                    capture_output=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.splitlines(), ['setup', "['--check', 'abc def']"])
