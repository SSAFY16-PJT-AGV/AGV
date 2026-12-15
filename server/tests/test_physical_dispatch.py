import unittest

from server.order_publisher import validate_order
from server.physical_dispatch import PhysicalDispatch
from server.physical_task_inbox import MAP, PhysicalTaskInbox
from server.physical_task_store import PhysicalTaskStore


def order(pick=True, oid=None):
    nodes = (['D07', 'N07', 'N01', 'D01'] if pick else ['D01', 'N01', 'N07', 'N02', 'D02'])
    return dict(order_id=oid or ('pick-1' if pick else 'place-1'), seq=1, map_id=MAP,
                nodes=nodes, released_until=nodes[-1],
                action_at_end=dict(type='load' if pick else 'unload', shelf='N01' if pick else 'N02',
                                   slot_id=1 if pick else 5, slot=1, item='milk'))


def prepare(dispatch, pick=True, robot='physical-1', **options):
    state = dict(authenticated=True, executor_ready=True, measured_wait=True, occupied=True,
                 incoming='E_D07' if pick else 'E_D01', received=10, map_id=MAP)
    state.update(options)
    return dispatch.authorize(robot, 's1', 'request-1', **state)


class Base(unittest.TestCase):
    def setUp(self):
        self.box = PhysicalTaskInbox(':memory:')
        self.addCleanup(self.box.close)
        self.store = PhysicalTaskStore(self.box)
        self.store.seed({1: 'milk', 5: 'empty'})
        self.dispatch = PhysicalDispatch(self.store, enabled=True, clock=lambda: 10)
        self.lease = prepare(self.dispatch)

    def submit(self):
        return self.dispatch.submit('physical-1', 's1', order(), self.lease)


class DispatchTests(Base):
    def test_publish_requires_bound_session_and_lease(self):
        with self.assertRaises(ValueError):
            validate_order('physical-1', order())
        for sid, lease in [('old', self.lease), ('s1', None), ('s1', object())]:
            self.assertEqual('blocked', self.dispatch.submit('physical-1', sid, order(), lease))
        self.assertEqual('pending', self.submit())
        self.assertEqual('blocked', self.submit())
        self.assertEqual(len(self.dispatch.outbox), 1)

    def test_invalid_proof_or_route(self):
        for option in (dict(received=1), dict(authenticated=False), dict(executor_ready=False),
                       dict(measured_wait=False), dict(occupied=False), dict(map_id='warehouse_01')):
            with self.assertRaises(ValueError):
                prepare(self.dispatch, **option)
        for change in (dict(seq=2), dict(nodes=['D07', 'D01']), dict(released_until='N07')):
            self.assertEqual('blocked', self.dispatch.submit('physical-1', 's1',
                                                             dict(order(), **change), self.lease))
        self.assertFalse(self.dispatch.outbox)

    def test_disconnect_keeps_claims(self):
        self.assertEqual('pending', self.submit())
        before = self.store.claims()
        self.dispatch.disconnect('physical-1')
        self.assertEqual(before, self.store.claims())
        self.assertEqual('unknown', self.store.status('pick-1'))
        self.assertEqual('blocked', self.submit())

    def test_shared_route_exclusive(self):
        self.assertEqual('pending', self.submit())
        other = prepare(self.dispatch, robot='physical-2')
        result = self.dispatch.submit('physical-2', 's1', order(oid='other'), other)
        self.assertEqual('blocked', result)
        self.assertEqual(1, len(self.dispatch.outbox))

    def test_restart_holds(self):
        self.submit()
        again = PhysicalTaskStore(self.box)
        self.assertEqual('unknown', again.status('pick-1'))
        self.assertTrue(again.claims())
        restarted = PhysicalDispatch(again, enabled=True, clock=lambda: 10)
        for session in ('s1', 'new-session'):
            lease = restarted.authorize('physical-1', session, 'next-request', authenticated=True,
                                        executor_ready=True, measured_wait=True, occupied=True,
                                        incoming='E_D07', received=10, map_id=MAP)
            result = restarted.submit('physical-1', session, order(oid='next-pick'), lease)
            self.assertEqual('blocked', result)
        self.assertEqual(restarted.outbox, [])
