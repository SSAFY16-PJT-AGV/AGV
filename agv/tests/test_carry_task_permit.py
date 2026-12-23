import unittest
from types import SimpleNamespace

from agv.link.controller import LinkController


class CarryTaskPermitTest(unittest.TestCase):
    def setUp(self):
        self.ctl = LinkController.__new__(LinkController)
        self.ctl.error = self.ctl.rejected = None
        self.ctl._strict_disconnect_latched = self.ctl._route_hold = False
        self.ctl.link = SimpleNamespace(connected=True, hold_ready=True,
                                        disconnect_pending=lambda: False,
                                        hold_pending=lambda: False)
        self.ctl.runner = SimpleNamespace(finished=False, state='hold', hold_reason='nav_hold',
                                          _end_lost=False, _parked='D02', _sent=(0., 0.), odo=10)
        order = {'order_id': 'test', 'released_until': 'D02'}
        self.ctl.book = SimpleNamespace(current=order, at_final_release=True)
        self.ctl.nav = SimpleNamespace(spur={'state': 'parked', 'parent': 'N02', 'node': 'D02'},
                                       at_node='D02')
        self.ctl._parking_target = 10
        self.ctl._task = {'order': order, 'task': SimpleNamespace(shelf='N02')}

    def test_parked_task_is_permitted_and_link_loss_revokes_it(self):
        self.assertTrue(self.ctl.permit_shelf_task())
        self.ctl.link.connected = False
        self.assertFalse(self.ctl.permit_shelf_task())

    def test_wrong_parked_shelf_or_motion_revokes_permit(self):
        self.ctl.nav.spur['parent'] = 'N01'
        self.assertFalse(self.ctl.permit_shelf_task())
        self.ctl.nav.spur['parent'] = 'N02'
        self.ctl.runner._sent = (.1, 0.)
        self.assertFalse(self.ctl.permit_shelf_task())

    def test_unrelated_order_is_rejected(self):
        self.ctl._task['order'] = {'order_id': 'other'}
        self.assertFalse(self.ctl.permit_shelf_task())


if __name__ == '__main__':
    unittest.main()
