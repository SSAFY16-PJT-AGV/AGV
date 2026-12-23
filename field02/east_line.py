"""Verify the eastbound straight stripe in one team linecam analysis.

For use after independent confirmation of the E10 heading only. This does
not establish pose, recognise a destination or issue a movement command.
"""
import math

import numpy as np


def east_line(an, previous_x=None):
    """Return the current straight stripe's control-row x or raise RuntimeError.

    Use the unfiltered runs. Where a transverse bar reaches the frame edge
    the normal width and border filters may remove the entire control row.
    A previous value can veto a jump but never replace a missing observation.
    """
    i = getattr(an, 'ctrl_idx', -1)
    mask = getattr(an, 'line_mask', None)
    raw = getattr(an, 'raw_all', None)
    if (not isinstance(mask, np.ndarray) or (an.w, an.h) != (320, 240)
            or mask.shape != (240, 320) or not raw or len(raw) != len(an.rows)
            or i < 5 or i+3 >= len(raw) or not 185 <= an.rows[i][0] <= 200):
        raise RuntimeError('invalid east camera analysis')
    if previous_x is not None and not math.isfinite(previous_x):
        raise RuntimeError('invalid preceding east stripe')
    cy = an.rows[i][0]
    yellow = an.patch_fracs.get('yellow', 0.) >= .06
    # The J07 branch leaves on the left and the J06 branch joins on the
    # left. Their common outside edge stays straight. On yellow the D06
    # shelf is on the right, so check the opposite edge instead.
    anchors, widths, others = [], [], []
    for j in range(i-5, i+4):
        y = an.rows[j][0]
        scale = float(y) / cy
        options = []
        for left, right in raw[j]:
            width = right-left+1
            if width < 8 or (not yellow and width > 78):
                continue
            edge = left if yellow else right
            approx = edge + (1 if yellow else -1) * (23.*scale-1.)/2.
            if abs(approx-160) <= 43:
                options.append((edge, width))
        if not options:
            raise RuntimeError('east stripe missing')
        edge, width = options[0] if yellow else options[-1]
        anchors.append((y, edge, width, scale))
        if 12 <= width/scale <= 34:
            widths.append(width/scale)
        if len(options) > 1:
            others.append(options[-1 if yellow else 0][0])
    if len(widths) < 4 or (len(others) >= 4 and max(others)-min(others) <= 9):
        raise RuntimeError('ambiguous east stripes')
    # Estimate width from the narrow part of this view, not the flare at
    # the merge. The projected stripe broadens toward the bottom of the frame.
    typical = float(np.percentile(widths, 25))
    points = []
    for y, edge, width, scale in anchors:
        expected = typical * scale
        if width < .62 * expected:
            raise RuntimeError('thin east stripe')
        x = edge + (1 if yellow else -1) * (min(width, expected)-1.)/2.
        points.append(x)
    if (max(points)-min(points) > 13
            or any(abs(a-b) > 6 for a, b in zip(points, points[1:]))):
        raise RuntimeError('east stripe turning or interrupted')
    # Require actual dark pixels between sampled rows, including any yellow
    # shelf bar. This prevents bridging a break using an extrapolated target.
    ys = np.arange(anchors[0][0], anchors[-1][0]+1)
    path = np.interp(ys, [a[0] for a in anchors], points)
    xx = np.rint(path).astype(int)[:, None] + np.arange(-3, 4)
    if np.any((mask[ys[:, None], xx] != 0).sum(axis=1) < 5):
        raise RuntimeError('east stripe not continuous')
    x = float(points[5])
    if abs(x-160.) > 32 or (previous_x is not None and abs(x-previous_x) > 12):
        raise RuntimeError('east stripe outside tracking window')
    return x
