# -*- coding: utf-8 -*-
"""차량을 구동하지 않고 조향 줄 관측과 메시지 경계만 확인한다."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agv.link import LinkController, MqttLink
from agv.link.observations import RouteObservations


class TestRouteObservations(unittest.TestCase):
    def setUp(self):
        self.obs = RouteObservations()

    def test_field_019_remaining_line_is_independent_of_command(self):
        # 019 inspection/timeline.csv, frames 2959..2962. Deliberately
        # withhold tracked and supply the opposite intent to catch fallback.
        for centers in ((147, 316), (146.5,), (147.5,), (148,)):
            self.obs.row(centers, True)
        self.obs.split("right", None)
        self.assertEqual(self.obs.drain(), [dict(type="split", cmd="right",
                                                tracked=None, remaining="left", overlap=False)])
        self.assertEqual(self.obs.drain(), [])

    def test_field_019_patch_and_merge_are_not_clean_splits(self):
        # Frames 2801..2810, patch still visible as the two lines rejoin.
        self.obs.row((7.5, 31.5, 127, 201.5), True, overlap=True)
        self.obs.row((169.5, 198), True)
        self.obs.row((176.5,), True)
        self.obs.split("right", "right")
        self.assertTrue(self.obs.drain()[0]["overlap"])

    def test_last_pair_first_single_and_reset(self):
        self.obs.row((147, 316), True)
        self.obs.row((118.5, 180.5), True)
        self.obs.row((176.5,), True)
        self.obs.row((118.5,), True)
        self.obs.split("left", "left")
        self.obs.split(None, None)
        self.assertEqual([m["remaining"] for m in self.obs.drain()], ["right", None])

    def test_no_assumptions_across_gaps_ties_or_aborted_splits(self):
        for middle in ((), (149.5,), (7.5, 133.5, 200.5)):
            self.obs.row((118.5, 180.5), True)
            self.obs.row(middle, True)
            self.obs.row((176.5,), True)
            self.obs.split("right", "right")
            self.assertIsNone(self.obs.drain()[0]["remaining"])
        self.obs.row((147, 316), True)
        self.obs.row((146.5,), True)
        self.obs.split("left", None, confirmed=False)
        self.assertIsNone(self.obs.drain()[0]["remaining"])

    def test_reacquisition_clears_old_pair_and_preserves_event_order(self):
        self.obs.row((147, 316), True, overlap=True)
        self.obs.turn("spur_out", "left")
        self.obs.patch("orange")
        self.obs.row((146.5,), True)
        self.obs.split("left", None)
        self.assertEqual(self.obs.drain(), [
            dict(type="turn", kind="spur_out", cmd="left"),
            dict(type="patch", color="orange"),
            dict(type="split", cmd="left", tracked=None, remaining=None, overlap=False)])

    def test_runner_observes_before_delayed_dispatch_without_altering_choice(self):
        from agv.runner import ExploreRunner
        runner = ExploreRunner.__new__(ExploreRunner)
        runner.route_observations = self.obs
        runner.pending, runner.held, runner.ex = {}, [], None
        runner.cfg = {"junction": {"confirm_frames": 3}}
        runner.speed_mm_s, runner.ctrl_ahead = 150, 116
        runner.split_onset, runner.split_as_tee, runner.decision = (0, 0), None, None
        runner.junc = SimpleNamespace(state="one", last_onset=None)
        runner.choice = "right"
        runner._emit(dict(type="patch", fields=dict(color="orange")))
        runner._emit_split(None)
        self.assertEqual(runner.held[1]["fields"]["choice"], "right")
        self.assertEqual(self.obs.drain(), [
            dict(type="patch", color="orange"),
            dict(type="split", cmd="right", tracked=None, remaining=None, overlap=False)])

    def test_publish_failure_does_not_change_order_or_stop_evidence(self):
        sink = Mock(side_effect=[OSError(), False, True])
        log = Mock()
        link = SimpleNamespace(connected=True, publish_observation=sink)
        nav = SimpleNamespace(m=SimpleNamespace(map_id="mat", version=1))
        ctl = LinkController(link, nav, {}, log=log)
        ctl.runner = SimpleNamespace(route_observations=self.obs)
        order = dict(order_id="trip", seq=1, map_id="mat@v1", nodes=["A", "B"],
                     released_until="B", action_at_end=dict(type="none"))
        ctl.book.commit(ctl.book.check(order))
        self.obs.turn("spur_out", "left")
        self.obs.split("left", None)
        self.obs.patch("purple")
        ctl._publish_observations()
        self.assertEqual([c[0][0] for c in log.call_args_list],
                         ["link_obs_failed", "link_obs_failed", "link_obs"])
        self.assertEqual(sink.call_args[0][0], dict(
            type="patch", color="purple", order_id="trip", seq=1, map_id="mat@v1",
            robot_session=ctl.session, obs_id=3))
        self.assertIsNone(ctl.error)
        self.assertEqual(ctl.book.current, order)
        self.assertFalse(ctl.book.finished)
        self.assertFalse(ctl._stopped)

    def test_nonretained_qos_one_without_a_broker(self):
        link = MqttLink.__new__(MqttLink)
        link.topic = lambda suffix: "agv/test/" + suffix
        link.c = Mock()
        link.c.publish.return_value = SimpleNamespace(rc=0)
        with patch("agv.link.mqtt.mqtt", SimpleNamespace(MQTT_ERR_SUCCESS=0)):
            self.assertTrue(link.publish_observation(dict(type="patch", color="purple")))
        args, kwargs = link.c.publish.call_args
        self.assertEqual(args[0], "agv/test/obs")
        self.assertEqual(json.loads(args[1]), dict(type="patch", color="purple"))
        self.assertEqual(kwargs, dict(qos=1, retain=False))


class TestRouteHoldInterface(unittest.TestCase):
    """MQTT callbacks and stop-request identity only. No runner or connection."""
    def setUp(self):
        with patch("agv.link.mqtt.mqtt", Mock()):
            self.link = MqttLink("test")
        self.nav = SimpleNamespace(m=SimpleNamespace(map_id="mat", version=1),
                                   where=lambda odo: {}, at_node=None, spur=None)
        self.ctl = LinkController(self.link, self.nav, {})
        self.link._on_connect(self.link.c, None, {}, 0)
        self.runner = SimpleNamespace(finished=False, state="follow", odo=0,
                                      route_observations=RouteObservations(), hold=Mock())
        self.ctl.runner = self.runner
        self.order = dict(order_id="trip", seq=1, map_id="mat@v1", nodes=["A", "B", "C"],
                          released_until="B", action_at_end=dict(type="none"))
        self.ctl.book.commit(self.ctl.book.check(self.order))
        self.identity = dict(robot_session=self.ctl.session, map_id="mat@v1", order_id="trip", seq=1)

    def receive(self, request=None, **kwargs):
        payload = self.identity if request is None else request
        msg = dict(topic="agv/test/hold", retain=False, qos=1,
                   payload=json.dumps(payload).encode("utf8"))
        msg.update(kwargs)
        self.link._on_message(self.link.c, None, SimpleNamespace(**msg))

    def test_station_can_see_braking_and_task_capabilities_together(self):
        self.runner._stop_req = dict(reason="nav_hold", node="B")
        state = self.ctl.state()
        self.assertEqual(state["task_capabilities"], {"observe": False, "pick_place": False})
        self.assertEqual((state["braking_at"], state["obs_id"], state["hold_ready"]), ("B", 0, False))

    def test_requires_exact_topic_envelope_and_live_identity(self):
        self.link.c.subscribe.assert_any_call("agv/test/hold", qos=1)
        self.assertEqual(self.ctl.state()["obs_id"], 0)
        self.ctl._obs_n = 9
        self.assertEqual(self.ctl.state()["obs_id"], 9)
        for attrs in (dict(topic="agv/other/hold"), dict(retain=True), dict(qos=0),
                      dict(qos=True), dict(payload=b"{"), dict(payload=b"\xff"),
                      dict(payload=b'{"seq": 2,' + json.dumps(self.identity).encode()[1:])):
            self.receive(**attrs)
        for attrs in (dict(robot_session="old"), dict(map_id="other"), dict(order_id="old"),
                      dict(seq=2), dict(seq=True), dict(seq=1.0), dict(resume=True)):
            self.receive(dict(self.identity, **attrs))
        self.receive({})
        self.ctl._watch_stop_fenced()
        self.runner.hold.assert_not_called()
        self.assertIsNone(self.ctl.error)
        self.receive()
        self.ctl._watch_stop_fenced()
        self.runner.hold.assert_called_once_with("nav_off_route")
        self.assertIsNone(self.ctl.error)

    def test_latch_fences_extension_and_stop_evidence_until_zero_output(self):
        self.receive()
        self.receive()
        self.ctl._handle_fenced(dict(self.order, seq=2, released_until="C"))
        self.assertEqual(self.ctl.book.current, self.order)
        self.assertIsNone(self.ctl.rejected)
        self.runner.state, self.runner.hold_reason = "hold", "nav_hold"
        self.nav.at_node = "B"
        self.runner._sent = (0.3, 0.3)
        self.ctl._watch_stop_fenced()
        self.assertIsNone(self.ctl.error)
        self.assertFalse(self.ctl._stopped)
        self.runner._sent = (0.0, 0.0)
        self.ctl._watch_stop_fenced()
        self.assertEqual(self.ctl.error, "nav_off_route")
        self.assertEqual(self.ctl.status(), "ERROR")
        self.assertFalse(self.ctl._stopped)
        self.assertFalse(self.ctl.book.finished)

    def test_completed_order_and_old_connection_are_ineligible(self):
        self.ctl.book.mark_finished()
        self.receive()
        self.ctl._watch_stop_fenced()
        self.runner.hold.assert_not_called()
        self.receive()
        self.link._on_disconnect(self.link.c, None, 1)
        self.assertEqual(self.link.poll_route_holds(), [])
        self.ctl._watch_stop_fenced()
        self.assertEqual(self.ctl.error, "link_lost")
        self.runner.hold.assert_called_once_with("link_lost")

    def test_hold_is_not_a_stop_report_and_link_loss_has_priority(self):
        self.runner.state = "pivot"
        self.runner.hold.return_value = False
        self.receive()
        for _ in range(2):
            self.ctl._watch_stop_fenced()
            self.assertEqual(self.ctl.status(), "MOVING")
            self.assertFalse(self.ctl._stopped)
        self.assertEqual(self.runner.hold.call_count, 2)
        self.link._on_disconnect(self.link.c, None, 1)
        self.ctl._watch_stop_fenced()
        self.runner.hold.assert_called_with("link_lost")
        self.assertEqual(self.ctl.error, "link_lost")

    def test_unobserved_order_ignores_hold(self):
        self.runner.route_observations = None
        self.assertNotIn("obs_id", self.ctl.state())
        self.receive()
        self.ctl._watch_stop_fenced()
        self.runner.hold.assert_not_called()

    def test_request_after_connection_and_only_in_empty_trip_mode(self):
        with patch("agv.link.mqtt.mqtt", Mock()):
            link = MqttLink("test2")
        link._on_connect(link.c, None, {}, 0)
        LinkController(link, self.nav, {}, tasks=object())
        self.assertFalse(link._hold_enabled)
        LinkController(link, self.nav, {})
        link.c.subscribe.assert_called_with("agv/test2/hold", qos=1)

    def test_hold_subscription_must_have_current_qos_one_ack(self):
        link = self.link
        link.c.subscribe.return_value = (0, 14)
        link._on_connect(link.c, None, {}, 0)
        self.assertFalse(self.ctl.state()["hold_ready"])
        link._on_subscribe(link.c, None, 13, [1])
        self.assertFalse(self.ctl.state()["hold_ready"])
        link._on_subscribe(link.c, None, 14, [1])
        self.assertTrue(self.ctl.state()["hold_ready"])
        link._on_disconnect(link.c, None, 1)
        self.assertFalse(self.ctl.state()["hold_ready"])
