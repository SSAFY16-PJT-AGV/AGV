from server.tests.test_physical_dispatch import Base, order, prepare
from server.tests.test_physical_task_inbox import reports, send


class HandoffTests(Base):
    def test_unload_cannot_start_from_a_different_stop(self):
        self.submit()
        for event in reports():
            send(self.box, event)
        self.assertTrue(self.store.apply_report('pick-1'))
        invalid = dict(order(False), nodes=['D07', 'N07', 'N02', 'D02'])
        lease = prepare(self.dispatch, False, incoming='E_D07')
        self.assertEqual('blocked', self.dispatch.submit('physical-1', 's1', invalid, lease))

    def test_rear_clear_is_not_pick_done(self):
        self.submit()
        self.assertFalse(self.store.rear_clear('pick-1', [('node', 'D04')]))
        self.assertTrue(self.store.rear_clear('pick-1', self.store.claims()))
        self.assertFalse(self.store.apply_report('pick-1'))
        self.assertEqual('milk', self.store.item(1))
        self.assertIn(('node', 'D01'), self.store.claims())

    def test_replayed_place_changes_inventory_once(self):
        self.submit()
        for event in reports():
            send(self.box, event)
        self.assertTrue(self.store.apply_report('pick-1'))
        self.assertEqual('empty', self.store.item(1))
        self.assertEqual('milk', self.store.cargo('physical-1'))
        self.assertEqual('pending', self.dispatch.submit('physical-1', 's1', order(False),
                                                         prepare(self.dispatch, False)))
        result, after = reports('place-1', 'unload', 'N02')
        send(self.box, after)
        self.assertFalse(self.store.apply_report('place-1'))
        send(self.box, result)
        self.assertTrue(self.store.apply_report('place-1'))
        for event in (result, after):
            send(self.box, event)
        self.assertFalse(self.store.apply_report('place-1'))
        self.assertEqual('milk', self.store.item(5))
        self.assertIsNone(self.store.cargo('physical-1'))
        self.assertIn(('node', 'D02'), self.store.claims())

    def test_mismatched_slot_and_unknown_never_commit(self):
        self.submit()
        task, after = reports()
        task['slot_id'] = 2
        after['slots'][0].update(state='unknown', item='unknown')
        for event in (task, after):
            send(self.box, event)
        self.assertFalse(self.store.apply_report('pick-1'))
        self.assertEqual('milk', self.store.item(1))
