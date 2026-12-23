"""Longitudinal tape identity for steering. Never mask junction detector input."""
from collections import namedtuple
from statistics import median


_Candidate = namedtuple('_Candidate', 'row x width matches reachable')


def stripes(an, minimum):
    """Join overlapping runs between rows, allowing one obscured scan.

    A wide T bar must not glue its two arms into a single path. A match
    consumes one endpoint of each stripe, in order of proximity.
    """
    paths = []
    for i, runs in enumerate(an.raw):
        points = [(i, (a+b)/2., b-a+1) for a, b in runs if b-a+1 >= minimum]
        pairs = []
        for k, path in enumerate(paths):
            j, x, width = path[-1]
            if i-j > 2:
                continue
            for p in points:
                _, y, w = p
                delta = abs(x-y)
                # Sloping arms can shift by more than the row spacing.
                # Compare their actual footprints, not a fixed angle.
                if max(width, w) < 2*min(width, w) and 2*delta < width+w:
                    pairs.append((i-j, delta, k, p))
        used, linked = set(), set()
        for _, _, k, p in sorted(pairs):
            if k not in used and p not in linked:
                paths[k].append(p)
                used.add(k)
                linked.add(p)
        paths.extend([p] for p in points if p not in linked)
    return [{i: (x, w) for i, x, w in path} for path in paths
            if len(path) >= 3 and an.rows[path[-1][0]][0]-an.rows[path[0][0]][0]
            >= min(p[2] for p in path)]


def overlap(a, b):
    return sum(2*abs(a[i][0]-b[i][0]) <= a[i][1]+b[i][1] for i in a.keys() & b.keys())


def on_spur_side(path, other, side):
    """Require separated tape footprints in the same order across rows."""
    shared = path.keys() & other.keys()
    sign = 1 if side == 'right' else -1
    return len(shared) >= 3 and all(
        2*sign*(path[i][0]-other[i][0]) > path[i][1]+other[i][1] for i in shared)


def _across_bar(an, paths, index, previous, side):
    """Confirm the current far stripe across a one-sided T, without coasting.

    The short near remnant may no longer qualify as a stripe. Require it
    in this image, on the old track, with a visible bar in between.
    """
    # A fork farther ahead must not disqualify the single stem below it.
    # Discard all rows shared with a competing path, including its tip.
    last_split = max((max(p) for j, p in enumerate(paths) if j != index), default=-1)
    far = {i: run for i, run in paths[index].items() if i > last_split}
    if (len(far) < 3 or an.rows[max(far)][0] - an.rows[min(far)][0]
            < min(width for _, width in far.values())):
        return False
    # At the far tip of the old stripe the arm can already displace its
    # midpoint. Fit the incoming axis from the steering row back.
    previous = {i: run for i, run in previous.items() if i >= an.ctrl_idx}
    if len(previous) < 3 or max(far) >= min(previous):
        return False
    top, bottom = max(far), min(previous)
    x, w = far[top]
    old, width = previous[bottom]
    if max(w, width) >= 2 * min(w, width):
        return False

    def projects_into(path, row, center, span):
        # One partially widened scan must not set the heading by itself.
        rows = sorted(path)
        slope = median((path[j][0] - path[i][0]) / (an.rows[j][0] - an.rows[i][0])
                       for i, j in zip(rows, rows[1:]))
        j = rows[-1]
        projected = path[j][0] + slope * (an.rows[row][0] - an.rows[j][0])
        return 2 * abs(projected - center) <= span

    if not (projects_into(far, bottom, old, width) and
            projects_into(previous, top, x, w)):
        return False

    bar = []
    near = 0
    for i in range(top + 1, max(previous) + 1):
        if i in previous:
            axis, span = previous[i]
        else:
            t = (an.rows[i][0] - an.rows[top][0]) / float(an.rows[bottom][0] - an.rows[top][0])
            axis, span = x + t * (old - x), w + t * (width - w)
        run = next(((a, b) for a, b in an.raw[i] if a <= axis <= b), None)
        if run is None:
            return False
        a, b = run
        size = b - a + 1
        # The boundary opposite the shelf must stay beside the mainline.
        if abs(axis - (a if side == 'right' else b)) > span:
            return False
        if size >= 2 * span:
            if bar and i != bar[-1] + 1:
                return False
            bar.append(i)
        elif i in previous and bar:
            if 2 * size <= span or abs(a + b - 2 * axis) > span:
                return False
            near += 1
    return len(bar) >= 2 and near >= 2


class LineMemory(object):
    """Follow one physical ribbon across a visit, independent of image centre."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.profile = {}
        self._incoming = None
        self.side = self.row = None
        self.excluded = self.locked = False
        self.candidates = []
        self.reason = 'ordinary'

    def select(self, an, minimum, ref, ok, side, line_width):
        if self.side != side:
            self.reset()
        self.side = side
        self.candidates = []
        self.excluded = False
        self.row = None
        paths = stripes(an, minimum)
        observations = []
        for p in paths:
            i = min(p, key=lambda j: abs(j-an.ctrl_idx))
            x, w = p[i]
            run = (x-(w-1)/2., x+(w-1)/2.)
            observations.append(_Candidate(i, x, w, overlap(p, self.profile), ok(run, x, an.w)))

        options = []
        detached = bool(self.profile) and not any(o.matches for o in observations)
        # A handoff changes the active profile to the far stem. Keep the
        # incoming axis only while each new image proves the same crossing.
        incoming = self.profile if detached else self._incoming
        self._incoming = None
        for k, (i, x, w, matches, reachable) in enumerate(observations):
            # A single stem at the bar is stronger evidence than the side
            # of two paths visible only beyond that stem.
            if (incoming and (detached or matches) and reachable
                    and _across_bar(an, paths, k, incoming, side)):
                why = 'crossbar'
            # An unrelated border beyond the steering envelope cannot turn
            # an established mainline into a spur. At first sight, use the
            # geometry of both arms even if only one is within reach.
            elif any(on_spur_side(paths[k], other, side)
                     for j, other in enumerate(paths) if j != k
                     and (matches < 3 or observations[j].matches or observations[j].reachable)):
                self.excluded = True
                why = 'spur'
            elif self.profile and not matches:
                why = 'disconnected'
            elif not reachable:
                why = 'jump'
            else:
                why = 'eligible'
            if why in ('eligible', 'crossbar'):
                options.append((-matches, abs(x-ref), abs(i-an.ctrl_idx), -len(paths[k]), k, i))
            self.candidates.append((i, x, w, matches, why))
        self.locked = self.locked or self.excluded
        if options:
            _, _, _, _, k, i = min(options)
            self.profile, self.row = paths[k], i
            self.reason = 'mainline' if self.locked else 'stripe'
            if self.candidates[k][-1] == 'crossbar':
                self.reason = 'crossbar'
                self._incoming = incoming
            return self.profile[i][0]

        # The local contrast pass has already required two shoulders and
        # vertical support. It must agree with the remembered line as well.
        if an.stem is not None and not self.excluded:
            i, (a, b) = an.stem
            x, w = (a+b)/2., b-a+1
            if self.profile:
                old, width = self.profile[min(self.profile, key=lambda j: abs(i-j))]
            else:
                # On entry the previous steering point is a piece of tape,
                # not a zero-width pixel. The width comes from recent scans.
                old, width = ref, line_width or 0.
            if w >= minimum and ok((a, b), x, an.w) and 2*abs(x-old) <= w+width:
                self.row, self.reason = i, 'local'
                self.profile = {i: (x, w)}
                return x
        self.reason = 'unconfirmed'
        return None
