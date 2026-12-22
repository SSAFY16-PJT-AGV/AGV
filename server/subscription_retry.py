"""Retry rejected MQTT subscription requests without blocking the network loop."""
import threading


class SubscriptionRetry:
    """One cancellable, backed-off retry per active observation connection.

    The owner holds its connection lock when scheduling or resetting. The
    callback runs under that same lock and must check that its client is still
    connected before subscribing again.
    """

    def __init__(self, lock, callback):
        self._lock = lock
        self._callback = callback
        self._timer = None
        self._delay = 1

    def reset(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._delay = 1

    def schedule(self):
        if self._timer is not None:
            return

        def run():
            with self._lock:
                if self._timer is not timer:
                    return
                self._timer = None
                self._callback()

        timer = threading.Timer(self._delay, run)
        timer.daemon = True
        self._timer = timer
        self._delay = min(self._delay * 2, 15)
        timer.start()
