import threading
import unittest
from unittest.mock import Mock

from agv.task.onboard_servo_stages import OnboardServoStages
from agv.task.target_binding import validate_target
from agv.task.onboard_server_entry import main


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.cmd = dict(op='pick', shelf='N02', slot=1, slot_id=5, item='milk',
                        center_mm=[123, 11, 15], yaw_deg=0)
        self.obs = dict(self.cmd, camera_pose='pose-a', sequence=7, depth_confirmed=True, state='milk')
        self.cal = dict(measured=True, camera_pose='pose-a', tolerance_mm=2, tolerance_deg=1, sequence=7)

    def test_neighbour_cube_is_not_the_target(self):
        self.assertTrue(validate_target(self.cmd, self.obs, self.cal))
        other = dict(self.obs, slot=2, slot_id=6)
        self.assertFalse(validate_target(self.cmd, other, self.cal))
        sdk = Mock()
        stages = OnboardServoStages(sdk, threading.Event(), calibration=self.cal,
                                    observe_target=lambda sample: other, shelf_stage=Mock(), clock=lambda: 1)
        for name in ('search_target', 'align', 'close'):
            sample = dict(sequence=7, received_at=1)
            self.assertEqual('unconfirmed_target', stages.run_stage(name, self.cmd, sample)['reason'])
        stages.shelf_stage.assert_not_called()
        self.assertFalse(sdk.mock_calls)

    def test_stale_or_uncalibrated_target_holds(self):
        for change in (dict(sequence=6), dict(depth_confirmed=False), dict(camera_pose='b'),
                       dict(center_mm=[170, 11, 15]), dict(yaw_deg=float('nan')), dict(item='juice')):
            self.assertFalse(validate_target(self.cmd, dict(self.obs, **change), self.cal))
        for cal in (None, {}, dict(self.cal, measured=False), dict(self.cal, tolerance_mm=float('inf'))):
            self.assertFalse(validate_target(self.cmd, self.obs, cal))
        with self.assertRaises(RuntimeError):
            main([])

    def test_place_requires_empty_and_matching_cargo(self):
        place = dict(self.cmd, op='place')
        for state, carrying, allowed in [('empty', 'milk', True), ('unknown', 'milk', False),
                                         ('milk', 'milk', False), ('empty', 'juice', False)]:
            self.assertEqual(allowed, validate_target(place, dict(self.obs, state=state,
                                                                  carrying=carrying), self.cal))

    def test_later_frame_is_rechecked_before_use(self):
        import time
        seen = []
        def observe(sample):
            seen.append(sample['sequence'])
            return self.obs if len(seen) == 1 else dict(self.obs, sequence=8, slot=2, slot_id=6)
        stage = OnboardServoStages(Mock(), threading.Event(), calibration=self.cal, observe_target=observe)
        def use_next(name, cmd, sample):
            sample['latest_frame']()
            return {'status': 'observed'}
        stage.shelf_stage = use_next
        sample = dict(sequence=7, received_at=time.monotonic(),
                      latest_frame=lambda: dict(sequence=8, received_at=time.monotonic()))
        self.assertEqual('unknown', stage.run_stage('align', self.cmd, sample)['status'])
        self.assertEqual([7, 8], seen)

    def test_lift_progress_is_not_proof_of_completion(self):
        on_shelf = dict(self.obs, carrying=None)
        held = dict(self.obs, state='empty', carrying='milk')
        for stage, expected in [('lift', (True, False)), ('lift_progress', (True, True)),
                                ('verify_lift', (False, True))]:
            with self.subTest(stage=stage):
                self.assertEqual(expected, tuple(validate_target(self.cmd, obs, self.cal, stage)
                                                 for obs in (on_shelf, held)))
                for invalid in (self.obs, dict(on_shelf, carrying='milk'), dict(held, carrying=None),
                                dict(held, carrying='juice'), dict(on_shelf, state='unknown'),
                                dict(held, slot_id=7), dict(on_shelf, sequence=4)):
                    self.assertFalse(validate_target(self.cmd, invalid, self.cal, stage))

    def test_handoff_requires_the_observed_change_at_the_same_slot(self):
        place = dict(self.cmd, op='place')
        held = dict(self.obs, state='empty', carrying='milk')
        released = dict(self.obs, state='milk', carrying=None)
        self.assertFalse(validate_target(self.cmd, self.obs, self.cal, 'verify_lift'))
        self.assertTrue(validate_target(self.cmd, held, self.cal, 'verify_lift'))
        self.assertTrue(validate_target(place, held, self.cal, 'release'))
        self.assertFalse(validate_target(place, released, self.cal, 'release'))
        for stage in ('retreat', 'verify_release'):
            self.assertTrue(validate_target(place, released, self.cal, stage))
            for bad in (held, dict(released, slot_id=1), dict(released, state='empty'),
                        dict(released, carrying='milk'), dict(released, depth_confirmed=False)):
                self.assertFalse(validate_target(place, bad, self.cal, stage))
