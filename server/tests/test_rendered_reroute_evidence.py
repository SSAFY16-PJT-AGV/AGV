import copy
import unittest

from server.tools.team_shelf_rendered_reroute_restart_test import verify_run


class RenderedEvidence(unittest.TestCase):
    def setUp(self):
        self.actions = []
        slots = [(n, 'empty', None) for n in range(1, 25)]
        for i, (product, src, dst) in enumerate([('juice', 4, 17), ('milk', 1, 5)], 1):
            slots[dst - 1] = (dst, 'occupied', product)
            for op, slot in [('pick', src), ('place', dst)]:
                self.actions.append(dict(world_id='a' * 32, action_id=op + product, request_id=product,
                                         agv_id='AGV_0%d' % i, product_type=product, action=op, slot_id=slot))
        self.before = dict(world_id='a' * 32, slots=slots, keys={'one': 'milk', 'two': 'juice'},
                           robots={'AGV_01': dict(x=1, y=2, yaw=0, carrying=False, interpolating=False),
                                   'AGV_02': dict(x=3, y=4, yaw=1, carrying=False, interpolating=False)})
        self.rows = [('web1-pickup', 2, 'juice')]

    def check(self, restored, rows):
        return verify_run(self.before, restored, self.actions, rows, 'pickup')

    def test_missing_reroute_cannot_pass(self):
        self.assertTrue(self.check(self.before, self.rows))
        for invalid in ([], [('web1-delivery', 3, 'milk')], [('web1-pickup', 0, 'milk')],
                        [('web1-pickup', 2, 'old')]):
            with self.assertRaises(ValueError):
                self.check(self.before, invalid)

    def test_unrelated_request_ids_cannot_pass(self):
        for a in self.actions:
            a['request_id'] = 'other'
        with self.assertRaises(ValueError):
            self.check(self.before, self.rows)

    def test_duplicated_action_fails(self):
        self.actions[0]['action_id'] = self.actions[1]['action_id']
        with self.assertRaises(ValueError):
            self.check(self.before, self.rows)

    def test_world_pose_and_cargo_must_survive(self):
        for key in ('world_id', 'slots', 'keys', 'robots'):
            with self.assertRaises(ValueError):
                self.check(dict(self.before, **{key: None}), self.rows)
        restored = copy.deepcopy(self.before)
        restored['robots']['AGV_02']['yaw'] = 9
        with self.assertRaises(ValueError):
            self.check(restored, self.rows)
        self.before['robots']['AGV_01']['carrying'] = True
        with self.assertRaises(ValueError):
            self.check(self.before, self.rows)
