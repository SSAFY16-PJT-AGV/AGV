# -*- coding: utf-8 -*-
"""Shelf turn and tape-end evidence in the travel camera.

Nothing here can acknowledge a route or command motion. The uncalibrated
fallback measures image alignment only. A ground projection, when supplied,
must be for this fixed camera pose and the same rectification as the input.
"""
import math
from collections import namedtuple

import cv2
import numpy as np


Stripe = namedtuple("Stripe", "i y x width")
Pose = namedtuple("Pose", "x far width aligned")


def stripe(an, i):
    """One credible strip in the forward corridor. Ignore distant clutter."""
    candidates = []
    for a, b in an.raw[i]:
        x, width = (a+b)*.5, b-a+1
        if abs(x-an.w*.5) <= .23*an.w:
            if not (.03*an.w <= width <= .28*an.w) or a <= 1 or b >= an.w-2:
                return None
            candidates.append(Stripe(i, an.rows[i][0], x, width))
    return candidates[0] if len(candidates) == 1 else None


def connected(a, b):
    return (a and b and max(a.width, b.width) <= 1.6*min(a.width, b.width)
            and abs(a.x-b.x) < .5*min(a.width, b.width))


def retreating_tip(an, last):
    """Only a narrowing cap within the old stripe may leave the last row."""
    if last is None or any(an.raw[:-1]) or len(an.raw[-1]) != 1:
        return False
    a, b = an.raw[-1][0]
    radius = .5*last.width+.01*an.w
    return (last.x-radius <= a <= b <= last.x+radius
            and b-a+1 < last.width)


def on_axis(an, samples, H, rc):
    """Project normalized image coordinates into (right, forward) mm."""
    pts = np.array([(p.x/an.w, p.y/an.h, 1.) for p in samples])
    xy = pts.dot(H.T)
    if np.min(np.abs(xy[:, 2])) < 1.e-8:
        return False
    right, forward = (xy[:, :2]/xy[:, 2:]).T
    if not np.all(np.diff(forward) < 0) or forward[-1] < 0 or forward[0]-forward[-1] < 10.:
        return False
    u = forward-forward.mean()
    slope = u.dot(right)/u.dot(u)
    offset = right.mean()-slope*forward.mean()
    residual = np.max(np.abs(right-(offset+slope*forward)))
    return (abs(math.degrees(math.atan(slope))) <= rc["dock_yaw_deg"]
            and abs(offset) <= rc["dock_offset_mm"] and residual <= rc["dock_offset_mm"]*.5)


def turn_pose(an, rc, ground=None):
    """Check a continuous stem across and ahead of the steering row."""
    k = an.ctrl_idx
    if k < 2 or k+1 >= len(an.rows):
        return None
    stem = stripe(an, k)
    near = stripe(an, k+1)
    if not connected(stem, near):
        return None
    points = [near, stem]
    for i in range(k-1, -1, -1):
        p = stripe(an, i)
        if not connected(points[-1], p):
            break
        points.append(p)
        if stem.y-p.y >= .19*an.h:
            break
    if len(points) < 4 or stem.y-points[-1].y < .095*an.h:
        return None
    points.reverse()
    # Fit the whole strip. A short fragment on just the steering row, a
    # competing arm or an abrupt bend is not a heading measurement.
    y = np.array([p.y-stem.y for p in points], dtype=float)
    xs = np.array([p.x for p in points])
    dy = y-y.mean()
    slope = dy.dot(xs)/dy.dot(dy)
    x = xs.mean()-slope*y.mean()
    if np.max(np.abs(xs-x-slope*y)) > .014*an.w:
        return None
    far = x-slope*.20*an.h
    if ground is not None:
        aligned = on_axis(an, points, ground, rc)
    else:
        # Compare at a fixed normalized separation, independent of scan
        # resolution. No pixel angle is interpreted as a chassis angle.
        aligned = (abs(x-.5*an.w) <= rc["dock_center_frac"]*an.w
                   and abs(far-x) <= rc["dock_skew_frac"]*an.w
                   and abs(far-.5*an.w) <= (rc["dock_center_frac"]+.015)*an.w)
    return Pose(stem.x, float(far), stem.width, bool(aligned))


def turn_heading(an, side, rc):
    """An incoming tape end can indicate heading even when laterally offset.

    Only for a stationary turn at a tee. It gives no permission to drive
    along the tape, and is never used as a metric vehicle angle.
    """
    k = an.ctrl_idx
    if k < 1 or k+2 >= len(an.raw_all) or an.line_mask is None or an.dropped_sides:
        return None
    points = []
    for i in range(k-1, k+3):
        row = an.raw_all[i]
        if len(row) != 1:
            return None
        a, b = row[0]
        p = Stripe(i, an.rows[i][0], .5*(a+b), b-a+1)
        if a <= 1 or b >= an.w-2 or not .05*an.w <= p.width <= .28*an.w:
            return None
        if points and not connected(points[-1], p):
            return None
        points.append(p)
    stem = points[1]
    inward = stem.x if side == "left" else an.w-1-stem.x
    if not stem.width <= inward <= .5*an.w:
        return None
    # Check the long sides and the perpendicular cut at the tip. A stripe
    # along the whole frame is not a shelf tip. Ignore its rounded corners.
    span = points[-1].y-points[0].y
    if span <= 0 or abs(points[0].x-points[-1].x)*.2*an.h > rc["dock_skew_frac"]*an.w*span:
        return None
    lo, hi = int(stem.x-.3*stem.width), int(stem.x+.3*stem.width)
    band = an.line_mask[:stem.y+1, lo:hi]
    length = np.argmax(band[::-1] == 0, axis=0)
    if len(length) < 6 or min(length) < .08*an.h or max(length) > .6*an.h:
        return None
    x = np.arange(len(length)) - (len(length)-1)*.5
    slope = x.dot(length)/x.dot(x)
    if abs(slope) > .06 or np.max(np.abs(length-length.mean()-slope*x)) > .06*stem.width:
        return None
    return stem


def floor_projection(cfg):
    data = cfg.get("geom", {}).get("dock_floor_h")
    if data is None:
        return None
    matrix = np.array(data, dtype=float)
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all() or np.linalg.matrix_rank(matrix) != 3:
        raise ValueError("geom.dock_floor_h must be a finite, nonsingular 3x3 matrix")
    return matrix


def red_square(frame):
    """Return a single intact red square in normalized image coordinates."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    mask = (((h <= 10) | (h >= 170)) & (s >= 82) & (v >= 45)).astype(np.uint8)
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    height, width = h.shape
    boxes = []
    for c in contours:
        area = cv2.contourArea(c)
        if not .0005*width*height <= area <= .05*width*height:
            continue
        x, y, w, z = cv2.boundingRect(c)
        if x <= 1 or y <= 1 or x+w >= width-1 or y+z >= height-1:
            continue
        poly = cv2.approxPolyDP(c, .035*cv2.arcLength(c, True), True)
        if len(poly) != 4 or not cv2.isContourConvex(poly):
            continue
        (cx, cy), (a, b), _ = cv2.minAreaRect(c)
        if min(a, b) >= .5*max(a, b) and area >= .75*a*b:
            boxes.append((cx/width, cy/height))
    return boxes[0] if len(boxes) == 1 else None


class EndTrack(object):
    """Follow the same approaching tip from above to below the control row."""

    def __init__(self):
        self.last = None
        self.count = 0
        self.crossing = None
        self.near = 0
        self.tip = None
        self.progress = False

    def update(self, an, odo):
        k = an.ctrl_idx
        bottom = len(an.rows)-1
        if bottom <= k:
            return "lost"
        # Build the connected ribbon from below, stopping at its first gap.
        base = stripe(an, bottom)
        if base is None:
            if self.crossing is not None and self.near >= 2 and self.progress and not any(an.raw):
                return "passed"
            return "lost"
        tip = base
        while tip.i > 0:
            other = stripe(an, tip.i-1)
            if not connected(tip, other):
                break
            tip = other
        if self.last and not connected(self.last, base):
            return "lost"
        self.last = base
        # Once the tip approaches, require a stable centred lower stem.
        if abs(base.x-an.w*.5) > .10*an.w:
            return "lost"
        # The top of a perspective-skewed strip can clip just one edge
        # on the control row. It still occupies that row, so it cannot
        # authorize the crossing. Require containment in the next stripe.
        if (tip.i == k+1 and len(an.raw[k]) == 1 and not any(an.raw[:k])
                and self.crossing is None and self.count):
            a, b = an.raw[k][0]
            if tip.x-.6*tip.width <= a <= b <= tip.x+.6*tip.width and b-a+1 < tip.width:
                self.tip = k
                return "cap"
        if tip.i <= k:
            if self.crossing is not None:
                return "lost"
            ctrl = stripe(an, k)
            if abs(ctrl.x-an.w*.5) > .10*an.w or abs(ctrl.x-base.x) > .045*an.w:
                return "lost"
            if self.tip is not None and tip.i > self.tip:
                self.progress = True
            self.tip = tip.i
            self.count += 1
            return "track"
        # A speck, one film frame of complete loss, a hole between two
        # strips, or a sideways departure cannot establish an endpoint.
        if (self.count < 2 or self.tip is None or self.tip < k-3
                or any(an.raw[:k+1]) or abs(base.x-an.w*.5) > .075*an.w):
            return "lost"
        if self.crossing is None:
            if tip.i == bottom:
                return "lost"
            self.crossing = odo
        elif tip.i < self.tip:
            return "lost"
        elif tip.i > self.tip:
            self.progress = True
        self.tip = tip.i
        self.near += 1
        return "near"
