"""Extend the existing per-order drive hold to the shelf receiver (Python 3.6)."""
import json

from .controller import LinkController


class AttendedController(LinkController):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pending_holds = []
        self.link.enable_route_hold()

    def state(self, now=None):
        state = super().state(now)
        state["hold_ready"] = self.link.hold_ready is True
        return state

    def _consume_route_hold(self):
        if self._route_hold:
            return
        for packet in self.link.poll_route_holds():
            if (packet.get("robot_session") == self.session and packet.get("map_id") == self.book.map_ref
                    and packet not in self._pending_holds):
                self._pending_holds.append(packet)
        if len(self._pending_holds) > 64 or getattr(self.link, "hold_overflow", False):
            self.error = "hold_overflow"
            self._route_hold = True
            if self.runner is not None:
                self.runner.stop("hold_overflow")
            return
        if self.book.current and not self.book.finished:
            self._check_hold(self.book.current)

    def _check_hold(self, order):
        expected = dict(robot_session=self.session, map_id=self.book.map_ref,
                        order_id=order.get("order_id"), seq=order.get("seq"))
        if expected in self._pending_holds:
            self._route_hold = True
            self._note("link_hold_requested", order_id=expected["order_id"], seq=expected["seq"])
            return True
        return False

    def _watch_stop(self):
        if self._route_hold and self.book.current is None:
            # The first order can be cancelled before it ever enters the book.
            if self.runner.state == "hold" and getattr(self.runner, "_sent", None) == (0.0, 0.0):
                self.error = self.error or "nav_off_route"
            return
        super()._watch_stop()

    def _step_task(self, now, frame):
        if self._task is not None and (self._route_hold or self._strict_disconnect_latched
                                      or getattr(self.link, "disconnect_pending", lambda: False)()
                                      or not self.link.connected or self.error):
            if not getattr(self, "_cancelled_arm", False):
                self._cancelled_arm = True
                cancel = getattr(getattr(self.tasks, "arm", None), "cancel_pending", None)
                if callable(cancel):
                    cancel()
            # A physical command already written to a servo is not retractable.
            # Never advance to another phase or claim a result after an interruption.
            self.error = self.error or "task_interrupted"
            return
        super()._step_task(now, frame)

    def _handle(self, payload):
        # A hold may race its order on different broker connections. Do not
        # resume the previous parked runner even for one frame in that case.
        try:
            order = payload if isinstance(payload, dict) else json.loads(payload)
        except (TypeError, ValueError, RecursionError):
            return super()._handle(payload)
        if isinstance(order, dict) and (self._check_hold(order) or not self.link.hold_ready):
            self._reject(order, "hold requested or subscription not ready")
            return
        return super()._handle(payload)
