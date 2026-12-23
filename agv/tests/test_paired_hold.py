"""Fault injection for an offline shoulder/elbow hold. No device imports."""
import unittest

from agv.task import paired_hold


class PairBus:
    def __init__(self):
        self.now = 0.
        self.latency = .055
        self.owner = True
        self.writes = []
        self.rows = {}
        for axis, position, goal in ((2, 564, 356), (3, 412, 499)):
            self.rows[axis] = dict(position=position, goal=goal, speed=150,
                                   torque=1, fault=0, pending=0, voltage=65,
                                   temperature=20, moving=int(axis == 2),
                                   drive=1144 if axis == 3 else 30)
        self.reads = 0
        self.on_read = None
        self.after_write = None

    def exclusive(self):
        return self.owner

    def read_pair(self):
        self.now += self.latency
        self.reads += 1
        if self.on_read:
            self.on_read(self)
        return {i: dict(r) for i, r in self.rows.items()}

    def hold_together(self, positions):
        self.writes.append(dict(positions))
        for i, goal in positions.items():
            self.rows[i].update(goal=goal, moving=0, drive=0)
        return self.after_write(self) if self.after_write else True

    def hold(self):
        return paired_hold.hold_pair(self, {2: 356, 3: 499}, clock=lambda: self.now)


class PairedHoldTest(unittest.TestCase):
    def test_far_goals_and_stalled_elbow_hold_both_in_one_call(self):
        bus = PairBus()
        result = bus.hold()
        self.assertEqual(result['status'], 'held')
        self.assertEqual(bus.writes, [{2: 564, 3: 412}])
        self.assertGreaterEqual(bus.reads, 4)
        self.assertFalse(result['physical_stop_verified'])

    def test_bad_request_cannot_write(self):
        for request in (None, {}, {2: 356}, {2: 356, 3: 499, 4: 460},
                        {2: True, 3: 499}, {2: 356, 3: 499.0}):
            bus = PairBus()
            result = paired_hold.hold_pair(bus, request, clock=lambda: bus.now)
            self.assertNotEqual(result['status'], 'held')
            self.assertEqual(bus.writes, [])

    def test_partial_start_requires_previously_owned_goals(self):
        for elbow, valid in ((411, True), (499, True), (420, False)):
            bus = PairBus()
            bus.rows[3]['goal'] = elbow
            result = paired_hold.hold_pair(bus, {2: 356, 3: 499}, previous={2: 563, 3: 411},
                                          clock=lambda: bus.now)
            self.assertEqual(result['status'] == 'held', valid)
            self.assertEqual(len(bus.writes), int(valid))

    def test_expired_write_cannot_prove_a_timely_hold(self):
        bus = PairBus()
        def delayed(rig):
            rig.now += .31
            return True
        bus.after_write = delayed
        result = bus.hold()
        self.assertNotEqual(result['status'], 'held')
        self.assertEqual(len(bus.writes), 1)

    def test_scheduling_delay_after_final_ownership_probe_cancels_stale_write(self):
        bus = PairBus()
        def slow_clock():
            bus.now += .052
            return bus.now
        result = paired_hold.hold_pair(bus, {2: 356, 3: 499}, clock=slow_clock)
        self.assertFalse(bus.writes)
        self.assertFalse(result['attempted'])

    def test_previous_must_also_be_a_complete_axis_pair(self):
        bus = PairBus()
        result = paired_hold.hold_pair(bus, {2: 356, 3: 499}, previous={2: 563},
                                      clock=lambda: bus.now)
        self.assertFalse(bus.writes)
        self.assertFalse(result['attempted'])

    def test_impossible_measured_pose_does_not_become_a_hold_target(self):
        for axis, position in ((2, 350), (2, 574), (3, 400), (3, 509)):
            with self.subTest(axis=axis, position=position):
                bus = PairBus()
                bus.rows[axis]['position'] = position
                self.assertFalse(bus.hold()['attempted'])
                self.assertFalse(bus.writes)

    def test_never_overwrites_foreign_goal_or_bad_feedback(self):
        for change in (dict(goal=498), dict(torque=0), dict(fault=1),
                       dict(pending=1), dict(voltage=55), dict(temperature=80),
                       dict(moving=2), dict(drive=2048), dict(position=412.0),
                       dict(position=1024), dict(position=True)):
            with self.subTest(change=change):
                bus = PairBus()
                bus.rows[3].update(change)
                self.assertNotEqual(bus.hold()['status'], 'held')
                self.assertEqual(bus.writes, [])

    def test_clock_or_ownership_loss_blocks_initial_write(self):
        for latency in (.4, float('nan'), -.01):
            bus = PairBus()
            bus.latency = latency
            self.assertNotEqual(bus.hold()['status'], 'held')
            self.assertFalse(bus.writes)
        for at in (0, 1):
            bus = PairBus()
            if at == 0:
                bus.owner = False
            else:
                bus.on_read = lambda rig: setattr(rig, 'owner', False)
            self.assertNotEqual(bus.hold()['status'], 'held')
            self.assertFalse(bus.writes)

    def test_loss_or_partial_confirmation_never_rewrites(self):
        for stage in (1, 2, 4):
            for change in ('lost', 'exception', 'fault', 'missing', 'foreign', 'late'):
                with self.subTest(stage=stage, change=change):
                    bus = PairBus()
                    def interrupt(rig):
                        if rig.reads != stage:
                            return
                        if change == 'lost':
                            rig.owner = False
                        elif change == 'exception':
                            raise OSError('disconnected')
                        elif change == 'fault':
                            rig.rows[2]['fault'] = 1
                        elif change == 'missing':
                            del rig.rows[2]
                        elif change == 'foreign':
                            rig.rows[2]['goal'] = 355
                        else:
                            rig.now += .5
                    bus.on_read = interrupt
                    result = bus.hold()
                    self.assertNotEqual(result['status'], 'held')
                    self.assertFalse(result['physical_stop_verified'])
                    self.assertEqual(len(bus.writes), int(stage > 1))

    def test_lost_write_ack_requires_complete_readback_and_never_repeats(self):
        for partial in (True, False):
            bus = PairBus()
            def uncertain(rig):
                if partial:
                    rig.rows[3]['goal'] = 499
                raise OSError('missing ack')
            bus.after_write = uncertain
            result = bus.hold()
            self.assertEqual(result['status'] == 'held', not partial)
            self.assertTrue(result['error'])
            self.assertEqual(len(bus.writes), 1)

    def test_goals_alone_cannot_confirm_hold(self):
        for fault in ('moving', 'offset', 'drift', 'high', 'frozen'):
            with self.subTest(fault=fault):
                bus = PairBus()
                def unreliable(rig):
                    if rig.reads < 2:
                        return
                    elbow = rig.rows[3]
                    if fault == 'moving':
                        elbow['moving'] = 1
                    elif fault == 'offset':
                        elbow['position'] = 420
                    elif fault == 'drift':
                        elbow['position'] = 411 + (rig.reads % 3)
                    elif fault == 'high':
                        elbow['drive'] = 1144
                    else:
                        rig.latency = 0.
                bus.on_read = unreliable
                result = bus.hold()
                self.assertNotEqual(result['status'], 'held')
                self.assertEqual(len(bus.writes), 1)
                self.assertLess(bus.reads, 200)

    def test_moving_first_feedback_needs_new_stable_window(self):
        bus = PairBus()
        bus.latency = .02
        def coasting(rig):
            rig.rows[2]['moving'] = int(rig.reads <= 3)
        bus.on_read = coasting
        self.assertEqual(bus.hold()['status'], 'held')
        self.assertGreaterEqual(bus.now, .18 - 1.e-6)
        self.assertEqual(len(bus.writes), 1)
