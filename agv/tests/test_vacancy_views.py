"""Only consistent positive vacancy evidence can authorize placing or verify a pick."""
from types import SimpleNamespace
import unittest

from agv.link.task_msgs import encode_result, encode_shelf
from agv.task import NullArm, Task, TaskExecutor
from agv.task.decide import combine_views, decide, merge_views, verify, view_from_perception


LAYOUT = SimpleNamespace(n=2, shelves={'rack': [5, 6], 'other': [7, 8]},
                         slot_marker={5: ('rack', 1), 7: ('other', 1)})
LOAD = Task('load', 'rack', 1, 'milk')
UNLOAD = Task('unload', 'rack', 1, 'milk')
CTX = dict(session='session', event_id='sample', ts=0., map_id='shop', slot_ids=[5, 6])


def sample(state, sid='rack', **extra):
    entry = dict(slot=1, state=state, center_mm=[180., 90., 100.])
    if state == 'milk':
        entry['marker_id'] = 30
    entry.update(extra)
    return dict(shelf=dict(ok=bool(sid), shelf_id=sid, x_mm=145., y_mm=0., yaw_deg=0.),
                slots=[entry, dict(slot=2, state='milk', marker_id=30, center_mm=[180., -90., 120.])])


def view(state, sid='rack', **extra):
    return view_from_perception(sample(state, sid, **extra), sid or 'rack', LAYOUT)


class VacancyViewTests(unittest.TestCase):
    def assert_unconfirmed(self, observed):
        self.assertEqual('unknown', observed.state_of(1))
        self.assertEqual('fail', decide(UNLOAD, observed, 'milk', 2)[0])
        self.assertEqual('verify_failed', verify(LOAD, observed, 'milk'))
        slot = encode_shelf(observed, 'before', CTX)['slots'][0]
        self.assertEqual(dict(slot=1, slot_id=5, state='unknown', item='unknown', product_type=None), slot)

    def test_only_consistent_frames_support_empty(self):
        empty, unknown = view('empty'), view('unknown')
        for frames in ([empty, unknown], [unknown, empty, empty], [empty, empty, unknown],
                       [empty, view('unknown', sid=None)]):
            with self.subTest(frames=frames):
                self.assert_unconfirmed(merge_views(frames))

    def test_pan_does_not_keep_a_stale_empty(self):
        for newer in (view('unknown'), view('unknown', sid=None)):
            self.assert_unconfirmed(combine_views(view('empty'), newer))

    def test_conflict_survives_a_later_empty_pan(self):
        milk, empty, unknown = view('milk'), view('empty'), view('unknown')
        for prior in (merge_views([milk, empty, empty]), merge_views([milk, unknown, unknown]),
                      combine_views(milk, empty), view('unknown', ambiguous=True)):
            with self.subTest(prior=prior):
                self.assert_unconfirmed(combine_views(prior, empty))

    def test_unseen_slot_can_recover_from_a_clean_pan(self):
        confirmed = merge_views([view('empty') for _ in range(3)])
        for prior in (view('unknown'), view('unknown', sid=None)):
            recovered = combine_views(prior, confirmed)
            self.assertEqual('place', decide(UNLOAD, recovered, 'milk', 2)[0])
            self.assertIsNone(verify(LOAD, recovered, 'milk'))

    def test_duplicate_and_untrusted_slots_cannot_report_vacancy(self):
        duplicate = sample('milk')
        duplicate['slots'].append(sample('empty')['slots'][0])
        for raw in (duplicate, sample('empty', slot=True), sample('empty', slot=1.0),
                    sample('empty', marker_id=30), sample('empty', ambiguous=True),
                    sample('empty', slot_id=6), sample('empty', slot_id=5.0),
                    sample('empty', shelf='other')):
            with self.subTest(raw=raw):
                observed = view_from_perception(raw, 'rack', LAYOUT)
                self.assert_unconfirmed(observed)
                self.assertEqual('milk', observed.state_of(2))

    def test_mismatched_internal_slot_cannot_authorize_actions(self):
        for changes in (dict(slot=2), dict(slot=True), dict(marker_id=30)):
            observed = view('empty')
            observed.slots[1] = observed.slots[1]._replace(**changes)
            with self.subTest(changes=changes):
                self.assertEqual(('fail', 'slot_unknown'), decide(UNLOAD, observed, 'milk', 2))
                self.assertEqual('verify_failed', verify(LOAD, observed, 'milk'))
                self.assert_unconfirmed(merge_views([observed, view('empty')]))

    def test_sparse_view_and_noninteger_target_cannot_place(self):
        observed = view('empty')
        for invalid in (True, 1.0):
            self.assertEqual(('fail', 'bad_task'), decide(UNLOAD._replace(slot=invalid), observed, 'milk', 2))
            self.assertEqual('verify_failed', verify(LOAD._replace(slot=invalid), observed, 'milk'))
        del observed.slots[1]
        self.assertEqual(('fail', 'slot_unknown'), decide(UNLOAD, observed, 'milk', 2))
        self.assertEqual('verify_failed', verify(LOAD, observed, 'milk'))

    def test_other_shelf_cannot_contribute_slot_evidence(self):
        own, other = view('unknown'), view('empty', sid='other')
        wrong = view_from_perception(sample('empty', sid='other'), 'rack', LAYOUT)
        for mixed in (merge_views([own, other, other]), combine_views(own, other),
                      combine_views(view('empty'), wrong), combine_views(wrong, view('empty'))):
            with self.subTest(mixed=mixed):
                self.assert_unconfirmed(mixed)
        self.assertEqual('fail', decide(UNLOAD, other, 'milk', 2)[0])
        self.assertEqual('verify_failed', verify(LOAD, other, 'milk'))


class VacancyExecutionTests(unittest.TestCase):
    class Arm(NullArm):
        def __init__(self):
            super().__init__()
            self.ops = []

        def start(self, cmd):
            super().start(cmd)
            self.ops.append(cmd['op'])
            self._res = {'ok': True, 'reason': None}

    def run_observations(self, task, samples, limit=3, pans=0):
        arm = self.Arm()
        frames = iter(samples)
        ex = TaskExecutor({}, SimpleNamespace(size=(1, 1)), LAYOUT, arm, {'1': 0.},
                          grab=lambda: SimpleNamespace(shape=(1, 1)), settle_s=0., n_looks=3,
                          max_look_frames=limit, max_pans=pans,
                          perceive=lambda *a, **kw: next(frames))
        ex.carrying = 'milk' if task == UNLOAD else None
        ex.start(task, 0.)
        for i in range(40):
            out = ex.step(.1 * i)
            if out is not None:
                return out, arm.ops
        self.fail('executor did not finish')

    def test_short_observation_cannot_place(self):
        out, ops = self.run_observations(UNLOAD, [sample('empty'), sample('milk')], limit=1)
        self.assertEqual('slot_unknown', out.reason)
        self.assertNotIn('place', ops)
        self.assertEqual('milk', out.carrying)

    def test_fewer_than_required_seen_frames_cannot_verify_load(self):
        out, ops = self.run_observations(LOAD, [sample('milk')] * 3 +
                                         [sample('unknown', sid=None)] * 2 + [sample('empty')])
        self.assertIn('pick', ops)
        self.assertEqual('verify_failed', out.reason)
        result = encode_result(out, CTX)
        self.assertEqual('failed', result['result'])
        self.assertEqual('unknown', result['shelf_state']['slots'][0]['state'])

    def test_pan_rechecks_without_forgetting_a_conflict(self):
        out, ops = self.run_observations(UNLOAD, [sample('milk'), sample('empty'), sample('empty')] +
                                         [sample('empty')] * 3 + [sample('milk')] * 3, pans=1)
        self.assertEqual(2, ops.count('observe'))
        self.assertNotIn('place', ops)
        self.assertEqual('slot_unknown', out.reason)

    def test_clean_pan_and_new_post_action_observation_are_independent(self):
        out, ops = self.run_observations(UNLOAD, [sample('unknown')] * 3 +
                                         [sample('empty')] * 3 + [sample('milk')] * 3, pans=1)
        self.assertTrue(out.ok)
        self.assertEqual(1, ops.count('place'))
        self.assertEqual('empty', out.before.state_of(1))
        self.assertEqual('milk', out.after.state_of(1))
