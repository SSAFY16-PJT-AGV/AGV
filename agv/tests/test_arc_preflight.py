"""Offline commissioning diagnostics must never move the robot or announce it online."""
import unittest
from unittest.mock import Mock


class PreflightTests(unittest.TestCase):
    def test_dark_view_and_disappearing_markers_are_not_confirmed(self):
        from agv.tools.arc_preflight import inspect_view
        for views in ([[], [], [], []], [[5, 30], [30], [5], [5, 30]],
                      [[5, 30], [5, 30], [5, 30], [5, 30]]):
            cam = Mock()
            detect = Mock(side_effect=[[Mock(id=n) for n in ids] for ids in views])
            found = inspect_view(cam, detect)
            self.assertEqual(found, sorted(set.intersection(*map(set, views))))
            cam.close.assert_called_once_with()

    def test_camera_closed_on_missing_frame(self):
        from agv.tools.arc_preflight import inspect_view
        cam = Mock()
        cam.read.return_value = None
        with self.assertRaises(RuntimeError):
            inspect_view(cam, Mock())
        cam.close.assert_called_once_with()

    def test_only_confirmed_subscription_is_reported(self):
        from agv.tools.arc_preflight import check_subscription
        for code, qos, expected in ((0, 1, True), (0, 128, False), (5, 1, False)):
            c = Mock()
            c.subscribe.return_value = (0, 42)
            def callbacks():
                c.on_connect(c, None, {}, code)
                if code == 0:
                    c.on_subscribe(c, None, 42, [qos])
            c.loop_start.side_effect = callbacks
            self.assertEqual(expected, check_subscription(
                c, 'physical-1', dict(host='localhost', port=1883), timeout=.01))
            c.publish.assert_not_called()
            c.disconnect.assert_called_once_with()
            if code == 0:
                c.subscribe.assert_called_once_with('agv/physical-1/order', qos=1)

    def test_no_plaintext_password(self):
        from agv.tools.arc_preflight import check_subscription
        c = Mock()
        with self.assertRaises(ValueError):
            check_subscription(c, 'physical-1', dict(host='localhost', port=1883,
                                                       username='test', password='example'))
        c.connect_async.assert_not_called()
