# -*- coding: utf-8 -*-
"""Passive evidence from the stock detectors. Never selects a line or a route."""


class RouteObservations(object):
    def __init__(self):
        self._pending = []
        self._reset()

    def _reset(self):
        self._pair = self._remaining = None
        self._overlap = False

    def row(self, centers, active, overlap=False):
        """Compare the last pair to the first single on the same steering row.

        Neither steering intent nor the follower's chosen x contributes here.
        A gap, extra segments or a tie cannot identify the surviving line.
        """
        if not active:
            self._reset()
            return
        self._overlap = self._overlap or overlap
        if len(centers) == 2:
            self._pair = tuple(centers)
            self._remaining = None
        elif len(centers) != 1:
            self._pair = self._remaining = None
        elif self._pair is not None:
            left, right = self._pair
            dl, dr = abs(centers[0] - left), abs(centers[0] - right)
            if dl != dr:
                self._remaining = "left" if dl < dr else "right"
            self._pair = None

    def split(self, cmd, tracked, confirmed=True):
        self._pending.append(dict(type="split", cmd=cmd, tracked=tracked,
                                  remaining=self._remaining if confirmed else None,
                                  overlap=self._overlap))
        self._reset()

    def patch(self, color):
        self._pending.append(dict(type="patch", color=color))

    def turn(self, kind, cmd):
        self._reset()
        self._pending.append(dict(type="turn", kind=kind, cmd=cmd))

    def drain(self):
        pending, self._pending = self._pending, []
        return pending
