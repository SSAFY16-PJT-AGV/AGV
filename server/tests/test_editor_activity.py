import unittest
from unittest.mock import Mock, patch

from server.order_activity import summarize


class ActivityTests(unittest.TestCase):
    def test_shelf_observation_retries_a_busy_tick_but_never_overrides_stale(self):
        from server.order_demo_app import status
        stale = dict(team_shelf_mode=True, stale=True, connected=False)
        fresh = dict(team_shelf_mode=True, stale=False, connected=True)
        for acquired, expected in ((True, fresh), (False, stale)):
            demo = Mock()
            demo.snapshot.side_effect = [stale, fresh]
            demo.lock.acquire.return_value = acquired
            with patch('server.order_demo_app._demo', return_value=demo):
                self.assertEqual(status(None), expected)
            demo.lock.acquire.assert_called_once_with(timeout=.05)
            self.assertEqual(demo.lock.release.call_count, int(acquired))
            self.assertEqual(demo.snapshot.call_count, 1 + int(acquired))

    def setUp(self):
        self.order = dict(request_id="first", product_id="juice", status="completed", assigned_robot="sim-r1")
        self.slots = ("first","juice",4,17,"completed")
        self.actions = [("pick","applied","a"),("place","applied","b")]

    def test_only_confirmed_slot_changes(self):
        row = summarize(self.order, self.slots, self.actions, True)
        self.assertEqual(row["quantity"], 1)
        self.assertEqual(row["changes"], [dict(slot=4,before=1,after=0),dict(slot=17,before=0,after=1)])
        self.assertEqual([e["action_id"] for e in row["actions"]], ["a","b"])
        self.assertIsNone(row["hold"])

    def test_unknown_world_does_not_confirm_completion(self):
        row = summarize(self.order, self.slots, self.actions, False)
        self.assertEqual(row["status"],"unknown")
        self.assertTrue(row["hold"])
        self.assertEqual(row["changes"],[])

    def test_no_double_apply_or_wrong_product(self):
        for bad in (self.actions[::-1],self.actions[:1],self.actions*2):
            row = summarize(self.order,self.slots,bad,True)
            self.assertEqual(row["status"],"unknown")
            self.assertFalse(row["changes"])
        self.assertTrue(summarize(dict(self.order,product_id="milk"),self.slots,self.actions,True)["hold"])

    def test_missing_reply_and_unaccepted_queue(self):
        pending = summarize(dict(self.order,status="active"),self.slots[:4]+("unknown",),
                            [("pick","unknown","a")],True)
        self.assertEqual((pending["status"], pending["changes"]), ("unknown", []))
        row = summarize(dict(self.order,status="unknown"),self.slots,[("pick","inflight","a")],True)
        self.assertTrue(row["hold"])
        self.assertFalse(row["changes"])
        queued = summarize(dict(self.order,status="queued"),None,[],True)
        self.assertFalse(queued["changes"])
        self.assertEqual(queued["status"],"queued")
