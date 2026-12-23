"""Read-only Jetson checks with an emulated SC packet handler."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
from unittest.mock import patch

from agv.tests.test_slot_pose import PoseCase

MAP = str(Path(__file__).resolve().parents[2] / 'maps' / 'mat_ssafy_v3.json')


class SlotControllerTests(PoseCase):
    def cli(self, *args):
        from agv.tools import slot_controller
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = slot_controller.main(list(args))
        self.assertFalse(self.bus.writes)
        self.assertFalse(self.owners)
        return code, out.getvalue(), err.getvalue()

    def test_read_without_profile_reports_torque_off_and_fault(self):
        self.bus.regs[4].update({40: 0, 65: 1})
        code, out, err = self.cli('--read')
        self.assertEqual(0, code, err)
        axes = json.loads(out)['axes']
        self.assertEqual(0, axes['4']['torque'])
        self.assertEqual(1, axes['4']['fault'])
        self.assertEqual(510, axes['1']['position'])
        self.assertEqual(70, axes['5']['speed'])
        self.assertEqual(0, axes['3']['load'])
        self.port.closePort.assert_called_once()

    def test_busy_port_never_opens(self):
        self.owners = ['other']
        from agv.tools import slot_controller
        with redirect_stderr(io.StringIO()):
            self.assertNotEqual(0, slot_controller.main(['--read']))
        self.sdk.PortHandler.assert_not_called()

    def test_setup_failure_closes_port(self):
        self.port.setBaudRate.return_value = False
        self.assertNotEqual(0, self.cli('--read')[0])
        self.port.closePort.assert_called_once()

    def test_incorrect_codec_rejected_before_real_io(self):
        with patch.object(type(self.bus), 'read2ByteTxRx', return_value=(1, 0, 0)):
            self.assertNotEqual(0, self.cli('--read')[0])
        self.assertEqual(self.bus.reads, [])
        self.port.closePort.assert_called_once()

    def test_profile_check_requires_same_robot_and_map(self):
        from agv.nav import NavMap
        from agv.slot_map import SlotMap
        self.write(map_id='mat_ssafy_v3@v0', ready={'N02': self._example()},
                   layout={'N02': SlotMap(NavMap.load(MAP)).binding('N02')}, pan_increases_toward='right')
        args = ['--check', str(self.path), '--map', MAP, '--robot']
        self.assertNotEqual(0, self.cli(*args, 'other')[0])
        self.sdk.PortHandler.assert_not_called()
        code, out, err = self.cli(*args, 'physical-1')
        self.assertEqual(0, code, err)
        self.assertTrue(json.loads(out)['start_verified'])
        self.port.closePort.assert_called_once()

    def _example(self):
        return {'3': self.profile['ready']['upper']['8']}

    def test_read_only_sdk_cannot_be_commissioned(self):
        from agv.nav import NavMap
        from agv.slot_map import SlotMap
        self.write(map_id='mat_ssafy_v3@v0', ready={'N02': self._example()},
                   layout={'N02': SlotMap(NavMap.load(MAP)).binding('N02')}, pan_increases_toward='left')
        with patch.object(self.bus, 'writeTxRx', None):
            self.assertNotEqual(0, self.cli('--check', str(self.path), '--map', MAP,
                                            '--robot', 'physical-1')[0])

    def test_capture_uses_goal_for_start_and_measured_position_for_ready(self):
        self.bus.regs[1][56] = 512
        code, out, err = self.cli('--capture-start')
        self.assertEqual(0, code, err)
        start = json.loads(out)
        self.assertFalse(start['measured'])
        self.assertFalse(start['round_trip_verified'])
        self.assertEqual(self.profile['start'], start['start'])
        self.assertEqual(self.profile['speeds'], start['speeds'])
        self.bus.regs[1][40] = 0
        code, out, err = self.cli('--capture-ready', 'N02', '3', '--map', MAP)
        self.assertEqual(0, code, err)
        ready = json.loads(out)
        self.assertFalse(ready['measured'])
        self.assertFalse(ready['round_trip_verified'])
        self.assertEqual('mat_ssafy_v3@v0', ready['map_id'])
        self.assertEqual([5, 6, 7, 8], ready['layout']['N02']['slot_ids'])
        self.assertEqual(-15, ready['layout']['N02']['arc']['angles_deg'][2])
        self.assertNotIn('pan_increases_toward', ready)
        self.assertEqual({'1': 512, '2': 400, '3': 501, '5': 530}, ready['ready']['N02']['3'])

    def test_layout_query_is_offline_and_not_a_motion_profile(self):
        code, out, err = self.cli('--layout', 'N02', '--map', MAP)
        self.assertEqual(0, code, err)
        report = json.loads(out)
        self.assertEqual('D02', report['layout']['N02']['stop'])
        self.assertEqual([5, 6, 7, 8], [s['slot_id'] for s in report['slots']])
        self.assertEqual([127.28, 127.28], report['slots'][0]['center_from_arc_mm'])
        self.assertEqual([127.28, -127.28], report['slots'][3]['center_from_arc_mm'])
        self.assertNotIn('ready', report)
        self.assertNotEqual(0, self.cli('--layout', 'D07', '--map', MAP)[0])
        self.sdk.PortHandler.assert_not_called()

    def test_old_unbound_v3_pose_is_rejected_before_hardware(self):
        self.write(map_id='mat_ssafy_v3@v0', ready={'N02': self._example()})
        self.assertNotEqual(0, self.cli('--check', str(self.path), '--map', MAP, '--robot', 'physical-1')[0])
        self.sdk.PortHandler.assert_not_called()

    def test_capture_checks_the_plan_before_opening_the_port(self):
        from agv.nav import NavMap
        nav = NavMap.load(MAP)
        nav.raw['shelf_ids'] = {'N02': [101, 102, 103, 104, 105]}
        with patch.object(NavMap, 'load', return_value=nav):
            code, _, _ = self.cli('--capture-ready', 'N02', '5', '--map', MAP)
        self.assertNotEqual(0, code)
        self.sdk.PortHandler.assert_not_called()

    def test_capture_rejects_unstable_start_and_wrong_map_slot(self):
        self.assertNotEqual(0, self.cli('--capture-ready', 'N02', '99', '--map', MAP)[0])
        self.sdk.PortHandler.assert_not_called()
        with patch.object(self.slot_pose, 'sleep', lambda dt: self.bus.regs[2].update({56: 410})):
            code, out, err = self.cli('--capture-start')
        self.assertNotEqual(0, code)
        self.assertFalse(out)
        self.assertIn('axis 2', err)

    def test_failed_read_is_reported_and_releases_lock(self):
        self.bus.read_result = (-1, 0)
        code, out, err = self.cli('--read')
        self.assertNotEqual(0, code)
        self.assertFalse(out)
        self.assertIn('axis 1', err)
        self.port.closePort.assert_called_once()
