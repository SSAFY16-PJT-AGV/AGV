# -*- coding: utf-8 -*-
"""Time the crossing of a mapped shelf arm, independently of T classification."""
from collections import namedtuple

import numpy as np

from .tee_geometry import _single_strip, arm_section, continuous_arm


# The visit is the navigator's actual armed leg, not a colour or a node id.
_Reading = namedtuple("_Reading", "visit side colour time odo x width p q offset count")


def two_arms(an):
    """A split dark bar reaching both image edges conflicts with a one-sided spur."""
    runs = an.raw_all[an.ctrl_idx]
    if len(runs) != 2:
        return False
    (a, b), (c, d) = runs
    return (a <= 1 and d >= an.w-2 and min(b-a+1, d-c+1) >= .25*an.w
            and c-b-1 <= .2*an.w)


def _measure(an, cfg, side, colour, tracked, prior, printed=None):
    """Measure a moving transverse strip inside the destination colour field.

    Work in coordinates with the expected branch to the left. Measure the
    bar along its normal, so observations before it reaches the steering
    row count. Neither a bright spot beside the upper stem nor a wide
    steering row determines the existence of the mapped branch.
    """
    w, h = an.w, an.h
    y = an.rows[an.ctrl_idx][0]
    hsv, dark = an.hsv, an.line_mask
    if (tracked is None or an.dropped_sides or hsv is None or dark is None
            or not an.mat_v or not .6*h < y < .9*h):
        return None
    if side == "right":
        hsv, dark, tracked = hsv[:, ::-1], dark[:, ::-1], w-1-tracked
        if printed is not None:
            printed = printed[:, ::-1]
    # Do not build a colour mask on the straight approach to the patch.
    if not np.any(dark[int(.5*h):y+1, :max(0, int(tracked-.12*w))]):
        return None
    patch = cfg["patch"]
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    neutral = min(cfg["line"]["s_max"], patch["s_min"])
    chroma = s.astype(np.uint16)*v
    if printed is None:
        tape = (s < neutral) & (v < .9*an.mat_v) & (chroma < .5*neutral*an.mat_v)
    else:
        # Low chroma alone cannot distinguish shaded print from tape.
        # Use the current colour field, still requiring the measured dark
        # tip, strong shoulders, connected stem and a moving transverse bar.
        tape = (s < neutral) & (v < an.mat_v) & ~printed

    # Two distinct sections above the branch plus an anchor below it.
    # The arm can cover the last section as it sweeps past the camera.
    top, upper = [_single_strip(tape, int(k*h), .05*w, .25*w) for k in (.40, .50)]
    bottom = _single_strip(tape, int(.97*h), .05*w, w)
    if top is None or upper is None or bottom is None:
        return None
    dy = float(bottom.y-top.y)
    covered = bottom.width > min(.25*w, 1.6*top.width)
    if covered:
        # Only the branch-side edge may disappear. The opposite edge must
        # still agree with the stem projected from the preceding approach.
        if prior is None or prior.count < 2 or prior.offset >= 0:
            return None
        p, width = prior.p, prior.width
        outer = top.center+p*dy+.5*width
        if abs(bottom.right-outer) > .18*width:
            return None
    else:
        if top.width > 1.6*bottom.width:
            return None
        p = (bottom.center-top.center)/dy
        width = top.width+(bottom.width-top.width)*(y-top.y)/dy
    x = top.center+p*(y-top.y)
    if (abs(p) > .4 or abs(x-tracked) > .75*width
            or abs(upper.center-x-p*(upper.y-y)) > .15*width
            or not .65*width <= upper.width <= 1.25*width):
        return None

    # Time the crossing by the centres of three vertical tape sections.
    # Require a connected arm, never extrapolate one from the colour alone.
    section = arm_section(tape, x, p, width, y, cfg["tee"])
    if section is None:
        return None
    arm, q, offset = section
    # A carried width can finish a crossing, never seed the next frame.
    if covered and (offset < 0 or arm[0].right+.2*width < bottom.y):
        return None
    d = int(width/4)
    if d < 2 or abs(offset) > .85*width:
        return None

    # Confirm the field on both sides of the stem over an area. A single
    # narrow hue sample is a poor reference on a glossy printed mat.
    region = hsv[top.y:upper.y+1]
    # One side must match exactly. Allow one OpenCV hue bin on the
    # other side only. This can never select or prolong a patch label.
    band = np.zeros(180, dtype=bool)
    for lo, hi in patch["colors"][colour]:
        band[lo:hi+1] = True
    adjacent = band | np.roll(band, 1) | np.roll(band, -1)
    hue = region[:, :, 0]
    strong = (region[:, :, 1] >= patch["s_min"]) & (region[:, :, 2] >= patch["v_min"])
    j, exact = int(upper.center), False
    for l, r in ((j-6*d, j-3*d), (j+3*d, j+6*d)):
        if l < 0 or r > w:
            return None
        area = np.s_[:, l:r]
        if (strong[area] & adjacent[hue[area]]).mean() < patch["on_frac"]:
            return None
        exact |= (strong[area] & band[hue[area]]).mean() >= patch["on_frac"]
    if not exact:
        return None
    if not continuous_arm(hsv, tape, dark, chroma, an.mat_v, neutral, top.y, bottom.y,
                          x, p, width, y, arm, q, offset, cfg["tee"], printed=printed):
        return None
    return x, width, p, q, offset


def observe(an, cfg, visit, colour, tracked, time, odo, prior, printed=None):
    """Return the reading and optionally the interpolated (time, odo) at the bar."""
    side = visit["side"]
    if (prior is not None and (prior.visit is not visit or prior.colour != colour
                               or prior.side != side or not 0 < time-prior.time < .2
                               or odo <= prior.odo)):
        prior = None
    fit = _measure(an, cfg, side, colour, tracked, prior, printed)
    if fit is None:
        return None, None
    x, width, p, q, offset = fit
    same = (prior is not None and abs(x-prior.x) <= .35*width
            and abs(width-prior.width) <= .2*width and abs(p-prior.p) <= .2
            and abs(q-prior.q) <= .2 and .02*width <= offset-prior.offset <= .45*width)
    count = prior.count+1 if same else 1
    now = _Reading(visit, side, colour, time, odo, x, width, p, q, offset, count)
    if count < max(2, cfg["tee"]["confirm_frames"]) or not prior.offset < 0 <= offset:
        return now, None
    f = -prior.offset/(offset-prior.offset)
    when = (prior.time+f*(time-prior.time), prior.odo+f*(odo-prior.odo))
    return now, (when, dict(mapped=True, stem_x=x if side == "left" else an.w-1-x,
                            stem_width_px=width, offset_y_px=offset, samples=count))
