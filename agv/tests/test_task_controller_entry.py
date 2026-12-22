import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from agv import explore
from agv.link.controller import LinkController
from agv.nav.navmap import NavMap


class EntryTests(unittest.TestCase):
    def test_tasks_cannot_override_no_arm(self):
        with patch.object(explore, 'settings_from_args') as settings, \
                patch.object(explore, 'open_camera') as camera, \
                patch.object(explore, 'make_motors') as motors:
            with self.assertRaises(SystemExit) as error:
                explore.main(['--mode', 'serve', '--tasks', '--no-arm'])
            self.assertEqual(error.exception.code, 2)
            settings.assert_not_called()
            camera.assert_not_called()
            motors.assert_not_called()

    def test_real_entry_forwards_controller_once(self):
        owner = MagicMock()
        controller = owner.__enter__.return_value
        with tempfile.TemporaryDirectory() as out, patch('agv.arm.apply_saved') as startup, \
                patch.object(explore, 'open_camera'), patch.object(explore, 'make_motors'), \
                patch.object(explore, 'ExploreRunner') as runner, patch.object(explore, 'EventLogger'), \
                patch.object(explore, '_start_link', return_value=(Mock(), Mock())) as link:
            runner.return_value.finished = True
            args = ['--mode', 'serve', '--tasks', '--map', 'maps/mat_ssafy_v3.json',
                    '--start', 'N02', '--enable-motors', '--out', out]
            from agv.task.onboard_server_entry import run_server_with_owner
            self.assertEqual(0, run_server_with_owner(explore.main, args, owner))
            startup.assert_not_called()
            link.assert_called_once()
            self.assertIs(controller, link.call_args[1]['controller'])

    def test_controller_timeout_profile(self):
        controller = Mock()
        controller.read_pose.return_value = {'1': 4, '5': 7}
        with patch('agv.arm.saved_pose', return_value={'1': 0, '5': 0}):
            for supplied, timeout in ((None, 30), (controller, 240)):
                tasks = explore._make_tasks(None, {}, 'agv1', None, controller=supplied)
                self.assertEqual(tasks.arm_timeout_s, timeout)
                if not supplied:
                    self.assertIsNone(tasks.arm.grip_fn)

    def test_no_task_executor_rejects_shelf_work(self):
        nav = Mock(m=NavMap.load('maps/mat_ssafy_v3.json'), at_node='N02')
        link = Mock(robot_id='physical-1', reconcile_key=None, connected=True)
        link.disconnect_pending.return_value = False
        ctl = LinkController(link, nav, nav.m.raw)
        ctl.runner = Mock(state='hold', finished=False)
        for op in ('pick', 'unload', 'unexpected'):
            ctl._handle(dict(order_id='o', seq=1, map_id='mat_ssafy_v3@v0',
                             nodes=['N02', 'D02'], released_until='D02',
                             action_at_end=dict(type=op, slot=1)))
            self.assertIsNotNone(ctl.rejected)
            nav.set_route.assert_not_called()

    def test_search_opt_in(self):
        from agv.task.onboard_command_cycle import OnboardCommandCycle
        seen = []
        def stage(name, cmd, sample):
            seen.append(name)
            return {'status': 'observed' if name == 'search_target' else 'failed'}
        for enabled in (False, True):
            seen[:] = []
            cycle = OnboardCommandCycle(stage, search_target=enabled)
            self.assertFalse(cycle({'op': 'pick', 'slot': 1},
                                   {'sequence': 1, 'latest_frame': lambda: {'sequence': 2}})[0])
            self.assertEqual(seen, (['search_target'] if enabled else []) + ['verify_empty'])
        seen[:] = []
        cycle = OnboardCommandCycle(stage, search_target=True, frame_timeout=.01)
        self.assertFalse(cycle({'op': 'pick', 'slot': 1},
                               {'sequence': 1, 'latest_frame': lambda: {'sequence': 1}})[0])
        self.assertEqual(seen, ['search_target'])
