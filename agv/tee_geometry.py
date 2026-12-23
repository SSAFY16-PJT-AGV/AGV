# -*- coding: utf-8 -*-
"""Image-space tests for a shelf T approached at an angle.

Coordinates are relative to the patch ROI, mirrored for a branch on the
left. Neither a map hint nor the angle between projected lines is a
measurement of the physical vehicle heading.
"""
import math
from collections import namedtuple

import numpy as np


class Strip(namedtuple("Strip", "y left right")):
    __slots__ = ()

    @property
    def center(self):
        return (self.left + self.right) / 2.

    @property
    def width(self):
        return self.right - self.left + 1


def _core(mask, first, last, x, y, slope, width):
    """Require a ribbon of real pixels on every row up to the junction."""
    rows = np.arange(first, last+1)[:, None]
    axis = np.rint(x + (rows-y)*slope).astype(np.int32)
    radius = int(width/4)
    if radius < 1 or axis.min() < radius or axis.max()+radius >= mask.shape[1]:
        return None
    ribbon = mask[rows, axis+np.arange(-radius, radius+1)]
    if not np.all(ribbon.mean(axis=1) >= .7):
        return None
    return rows, axis


def fit(stem, arm, tape, opposite, control, tracked, cfg):
    """Intersect two independently observed stripes, not a widened scan row."""
    top, upper, lower, bottom = stem
    far, near = arm
    p = (bottom.center-top.center)/(bottom.y-top.y)
    q = (near.center-far.center)/(near.y-far.y)
    # In the canonical view the stem recedes to the left, the arm to
    # the right. Reject a shallow fork or two nearly parallel tracks.
    norm, arm_norm = math.hypot(p, 1), math.hypot(q, 1)
    if not .1 < p < .8 or q > -.7 or abs(1+p*q) > .4*norm*arm_norm:
        return None
    y = top.y + (far.center-top.center)/(p-q)
    x = top.center + p*(y-top.y)
    widths = [b.width for b in stem]
    width = sum(widths)/(len(widths)*norm)
    # Leave the outer tenth of the stem on each side for edge blur.
    if (not upper.y < y < lower.y or max(widths) > 1.5*min(widths)
            or any(not .55*width <= b.width/arm_norm <= 1.5*width for b in arm)
            or any(abs(x+p*(b.y-y)-b.center) > .2*width for b in (upper, lower))
            or abs(y-control) > .15*width or abs(x+p*(control-y)-tracked) > .4*width):
        return None
    # Measure extension along the branch rather than horizontally.
    reach = ((far.right-x)*(-q)+y-far.y)/arm_norm
    if reach/width <= max(cfg["width_k"]-.5, cfg["ext_k"]+.5):
        return None
    main = _core(tape, top.y, bottom.y, x, y, p, width)
    if main is None or _core(tape, far.y, int(round(y)), x, y, q, width) is None:
        return None
    rows, axis = main
    # A skewed crossing may have its opposite arm well below the bar.
    distance = int(math.ceil(cfg["other_k"]*width))
    if distance <= int(width/4)+2 or axis.min() < distance:
        return None
    other = opposite[rows, axis+np.arange(-distance, -int(width/4))]
    linked = np.count_nonzero(~other, axis=1) <= 2
    if np.any(linked[1:] & linked[:-1]):
        return None
    return dict(oblique=True, local_contrast=True, stem_width_px=width,
                width_k=round(reach/width+.5, 2), ext_k=round(reach/width-.5, 2),
                offset_y_px=y-control, stem_x=x+p*(control-y), stem_slope=p)


def _single_strip(mask, y, minimum, maximum):
    """One stripe across a three-pixel slice. Do not bridge a missing stripe."""
    row = mask[y-1:y+2].sum(axis=0) >= 2
    edges = np.flatnonzero(np.diff(np.r_[False, row, False])).reshape(-1, 2)
    # Ignore a sliver of unprinted floor on the image boundary. A second
    # interior stripe, even a narrow one, still vetoes a fit.
    spans = [(int(a), int(b-1)) for a, b in edges if b-a >= minimum
             and not ((a == 0 or b == len(row)) and b-a <= .1*len(row))]
    if len(spans) == 1 and spans[0][1]-spans[0][0]+1 <= maximum:
        return Strip(y, *spans[0])


def _contrast(strip, value, chroma, colour):
    """Compare the tape core with the two adjacent regions of printed mat."""
    d = strip.width//4
    if d < 2:
        return False
    rows = slice(strip.y-1, strip.y+2)
    core = np.s_[rows, strip.left+d:strip.right+1-d]
    v, c = value[core].mean(), chroma[core].mean()
    # Give the blur boundary some clearance. Near the bottom edge the
    # visible shoulder can be shorter, but still needs its own evidence.
    margin = max(1, d//4)
    if strip.left <= margin or strip.right+1+margin >= value.shape[1]:
        return False
    for a, b in ((strip.left-3*d, strip.left-margin),
                 (strip.right+1+margin, strip.right+1+3*d)):
        edge = np.s_[rows, max(0, a):b]
        if (colour[edge].shape[1] < d//2 or colour[edge].mean() <= .5
                or v >= .85*value[edge].mean()
                or c >= .6*chroma[edge].mean()):
            return False
    return True


def arm_section(tape, x, p, width, control, cfg):
    """Intersect the projected branch centreline with the measured main line."""
    w = tape.shape[1]
    # Sample the branch *vertically*, independently of the steering row.
    # Use both edges of the bar, not just the first dark pixel to arrive.
    reach = max(cfg["ext_k"]+.5, cfg["width_k"]-.5)
    tip = int(x-reach*width)
    base = int(x-width)
    if tip < .25*width or base-tip < 6 or x+width >= w:
        return None
    arm = []
    for col in (base, (base+tip)//2, tip):
        b = _single_strip(tape.T, col, .55*width, 1.55*width)
        if b is None:
            return None
        arm.append(b)
    near, middle, far = arm
    q = (near.center-far.center)/(near.y-far.y)
    if (abs(q) > .4 or abs(q+p) > .4
            or abs(middle.center-near.center-q*(middle.y-near.y)) > .15*width):
        return None
    # Intersect x = x_ctrl + p*(y-control) and y = y_near + q*(x-x_near).
    offset = (near.center+q*(x-near.y)-control)/(1-p*q)
    return arm, q, offset


def continuous_arm(hsv, tape, dark, chroma, mat, neutral, first_y, last_y,
                   x, p, width, control, arm, q, offset, cfg, printed=None):
    """Require real contact, an outer dark tip and no opposite extension."""
    s, v, w = hsv[:, :, 1], hsv[:, :, 2], tape.shape[1]
    near, _, far = arm
    tip = far.y
    # Keep an original dark tip beyond the configured reach. A neutral
    # shadow or a bright reflection alone cannot create a branch.
    d = int(width/4)
    if d < 1:
        return False
    outer = dark[int(far.center)-d:int(far.center)+d+1, max(0, tip-2*d):tip+1]
    if outer.mean() < .5:
        return False
    # Inside the fitted ribbons only, a glint may reduce luminance
    # contrast while leaving substantially less chroma than the floor.
    # It cannot supply an edge, a stem anchor, or the dark outer tip.
    interior = tape | ((s < .5*neutral) & (chroma < .25*neutral*mat) & (v < mat))
    main = _core(interior, first_y, last_y, x, control, p, width)
    if main is None or _core(interior.T, tip, int(round(x+p*offset)),
                             near.center, near.y, q, width) is None:
        return False
    rows, axis = main
    distance = int(math.ceil(cfg["other_k"]*width))
    if distance <= d+2 or axis.max()+distance >= w:
        return False
    # A diagonal crossing can leave the steering row entirely. Check every
    # row alongside the fitted stem, including saturated dark tape.
    other = np.s_[rows, axis+np.arange(d, distance+1)]
    muted = (s[other] < neutral) & (v[other] < .95*mat)
    if printed is not None:
        muted &= ~printed[other]
    opposite = (dark[other] != 0) | muted
    linked = np.count_nonzero(~opposite, axis=1) <= 2
    return not np.any(linked[1:] & linked[:-1])


def surface(hsv, dark, mat, probes, control, tracked, colour, neutral, cfg):
    """Fit a near-transverse T in scan space, oriented with the arm on the left.

    The global dark mask may fragment the bar and bias the follower towards
    its tip. Use the follower only as a proximity check. Require separate
    observations on both sides of the junction, even outside the patch ROI.
    """
    h, w = dark.shape
    if not 0 < probes[0] < probes[1] < control < probes[2] < probes[3] < h-1:
        return None
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    # S*V scales with channel spread. Retain faint neutral tape only where
    # both neighbouring shoulders corroborate the local contrast below.
    chroma = s.astype(np.uint16)*v
    tape = (s < neutral) & (v < .9*mat) & (chroma < .5*neutral*mat)
    stem = []
    for y in probes:
        b = _single_strip(tape, y, .05*w, .25*w)
        if b is None or not _contrast(b, v, chroma, colour):
            return None
        stem.append(b)
    first, last = stem[0], stem[-1]
    dy = float(last.y-first.y)
    p = (last.center-first.center)/dy
    x = first.center+p*(control-first.y)
    width = first.width+(last.width-first.width)*(control-first.y)/dy
    if (abs(p) > .4 or tracked > x+.7*width
            or max(b.width for b in stem) > 1.6*min(b.width for b in stem)
            or any(abs(x+p*(b.y-control)-b.center) > .15*width for b in stem)):
        return None

    section = arm_section(tape, x, p, width, control, cfg)
    if section is None:
        return None
    arm, q, offset = section
    near = arm[0]
    if not all(_contrast(b, v.T, chroma.T, colour.T) for b in arm):
        return None
    if abs(offset) > .4*width or not near.left <= control <= near.right:
        return None
    # A reflection can pull the tracker onto the branch. Only use this
    # observation between the measured near section and the stem, with
    # continuous tape right through the tracked point on all three rows.
    if tracked < x-.7*width:
        if tracked < near.y or not np.all(tape[control-1:control+2, int(tracked):int(x)+1]):
            return None
    if not continuous_arm(hsv, tape, dark, chroma, mat, neutral, first.y, last.y,
                          x, p, width, control, arm, q, offset, cfg):
        return None
    return dict(surface=True, local_contrast=True, stem_x=x, stem_slope=p,
                stem_width_px=width, offset_y_px=offset, arm_slope=q)
