"""Follow a spur stem, cross its bar and hand off to the mapped mainline."""
import cv2
import numpy as np

from .linecam import TeeTracker, _runs
from .nav.navigator import Hyp, Navigator
from .nav.navmap import FWD


class SpurNavigator(Navigator):
    def __init__(self, navmap, start, **kwargs):
        if kwargs.get("start_dir", FWD) != FWD:
            raise ValueError("face the mainline at a spur end")
        super(SpurNavigator, self).__init__(navmap, **kwargs)
        self.hyps = []  # No mainline edge until the exit is actually acquired.
        self.departure = Inward(navmap, start)

    def set_route(self, nodes, release=None):
        d = self.departure
        if d:
            edge = self.m.spur_exit(d.origin, nodes, release)
            if d.phase != "ready" and d.edge != edge:
                raise ValueError("cannot change exit during departure")
            side = self.m.spur_side_at(d.parent, self.m.dir(edge))
        super(SpurNavigator, self).set_route(nodes, release)
        if d:  # Commit the exit only after the full order has passed validation.
            if d.phase == "ready" and d.edge != edge:
                d.reset_confirmation()
            d.edge, d.side = edge, side

    def resumed(self):
        super(SpurNavigator, self).resumed()
        if self.departure and self.departure.phase == "ready":
            self.departure.reset_confirmation()

    def spur_exited(self, odo=None):
        self.departure = None
        super(SpurNavigator, self).spur_exited(odo)


class Inward(object):
    def __init__(self, m, start):
        self.origin, self.parent = start, m.spur_parent(start)
        entries = [e for e in m.raw["edges"] if e["to"] == start]
        if (len(entries) != 1 or not entries[0].get("bidirectional")
                or entries[0].get("directed") or not entries[0].get("id")
                or not self.parent or not m.spur_side_at(self.parent)
                or m.nodes[self.parent]["crossing"] or not m.nodes[self.parent]["color"]
                or not 0 < m.spur_length(start) < float("inf")):
            raise ValueError("expected one reversible spur with a marked junction")
        self.incoming = entries[0]["id"] + "~r"
        self.length = m.spur_length(start)  # Interpolation for the server only.
        self.color = m.nodes[self.parent]["color"]
        self.count = self.crossed = 0
        self.misses = 0
        self.band_source = self.guidance = None
        self.surface = False
        self.closest = self.furthest_top = -1
        self.stalled_s = self.coast_s = 0.0
        self.edge = self.side = self.pivot_at = self.previous = None
        self.phase = "ready"
        self.ready_s = 0.
        self.ready_axis = None
        self.wait_reason = None

    def reset_confirmation(self):
        """Discard pre-motion observations, never renew the time budget."""
        self.count = 0
        self.ready_axis = self.previous = self.band_source = None
        self.closest = self.furthest_top = -1
        self.surface = False

    def report(self, geom, odo):
        if self.phase == "ready":
            return self.origin, None, None, None, geom.along(self.incoming, 0), "start"
        if self.phase == "pivot":
            return self.parent, None, None, None, geom.node_pose(self.parent), "node"
        p = min(1.0, odo / self.length)
        return self.origin, [self.origin, self.parent], self.parent, p, geom.along(self.incoming, p), "spur"

    @staticmethod
    def band(an, cfg, x, width):
        # Use the existing row runs, including those too wide for steering.
        gap = cfg["tee"].get("join_gap_k", 0.0) * width
        rows = [TeeTracker._join(runs, gap) for runs in an.raw_all]
        hits = [i for i, runs in enumerate(rows)
                if any(b-a+1 >= cfg["tee"]["width_k"] * width and a-width <= x <= b+width
                       for a, b in runs)]
        if not hits:
            return None
        # An intervening row can be partly obscured, but it must still be
        # wider than a normal branch stem (the stock TeeTracker clear test).
        for row in rows[hits[0]:hits[-1]+1]:
            if not any(b-a+1 > 2*width and a-width <= x <= b+width for a, b in row):
                return None
        return hits[0], hits[-1]

    @staticmethod
    def _wings(an, cfg, x, width, frame, i, rim=False):
        if frame is None or an.mat_v is None or width <= 0:
            return None
        gap = cfg["tee"].get("join_gap_k", 0.) * width
        ends = TeeTracker._join(an.raw[i], gap)
        if len(ends) != 2:
            return None
        (a, b), (c, d) = ends
        left, right = b - a + 1, d - c + 1
        if not b < x < c or left + right < cfg["tee"]["width_k"] * width:
            return None
        if rim:
            # At a curved lower rim, both pieces must extend from the
            # preceding scan row of the same bar, even if a tip tapers.
            if not i or not all(any(l <= (u+v)/2. <= h for l, h in an.raw[i-1])
                                for u, v in ends):
                return None
        elif min(left, right) < width:
            return None
        # Do not bridge a coloured patch or the light mat between two lines.
        y = an.rows[i][0]
        hsv = cv2.cvtColor(frame[y:y+1, b+1:c], cv2.COLOR_BGR2HSV)
        if hsv[:, :, 1].max() < cfg["line"]["s_max"] and hsv[:, :, 2].max() < an.mat_v:
            return a, b, c, d
        return None

    @classmethod
    def paired_band(cls, an, cfg, x, width, frame):
        """Two broad ends at the same height, with neutral tape between them.

        This is only a candidate. It cannot initiate a departure or change the
        black mask used by the mainline follower and the junction detectors.
        """
        groups = []
        previous = None
        for i in range(len(an.raw)):
            ends = cls._wings(an, cfg, x, width, frame, i)
            if ends is None:
                continue
            a, b, c, d = ends
            if (previous and groups[-1][1] == i - 1
                    and max(a, previous[0]) <= min(b, previous[1])
                    and max(c, previous[2]) <= min(d, previous[3])):
                groups[-1] = (groups[-1][0], i)
            else:
                groups.append((i, i))
            previous = (a, b, c, d)
        bands = [(top, bottom) for top, bottom in groups if top < bottom]
        return bands[0] if len(bands) == 1 else None

    @classmethod
    def observe_band(cls, an, cfg, x, width, frame, previous, furthest_top):
        """A split bar must continue the last observed bar in the image."""
        solid = cls.band(an, cfg, x, width)
        if previous is not None and (solid is None or solid[0] == solid[1]):
            # A lone hit can be an unrelated fragment below the two real ends.
            pair = cls.paired_band(an, cfg, x, width, frame)
            if pair and pair[0] <= previous[1] + 1 and pair[1] >= furthest_top:
                return pair, "paired"
        return solid, "direct" if solid else "missing"

    def _can_follow_stem(self, an, x, need):
        """Brief bar dropout: steer only on a currently visible aligned stem."""
        i = an.ctrl_idx
        if self.misses >= need or self.previous[1] >= i or i+1 >= len(an.raw):
            return False
        for runs in an.raw[i:i+2]:
            if len(runs) != 1:
                return False
            a, b = runs[0]
            if not a <= x <= b or b - a + 1 > 2*self.width:
                return False
        return True

    @staticmethod
    def _axis_visible(an, line, src, x, bottom):
        """Check the pixels between scan rows before accepting faint tape."""
        if bottom >= an.ctrl_idx:
            return False
        top, end = an.rows[bottom+1][0], an.rows[an.ctrl_idx][0]+1
        axis = src[top:end, int(x):int(x)+1]
        hsv = cv2.cvtColor(axis, cv2.COLOR_BGR2HSV)
        black = an.line_mask[top:end, int(x)] != 0
        tape = (hsv[:, 0, 1] < line["s_max"]) & (hsv[:, 0, 2] < an.mat_v)
        return bool((black | tape).all())

    @classmethod
    def _surface_band(cls, an, cfg, frame, x, width, starting):
        """Verify a faint stem between real dark anchors on a marked T.

        The steering row can clip a reflective stripe down to a thin sliver.
        Measure its footprint on the near rows. A connected, darker-than-mat
        surface must reach a wide crosspiece with black on BOTH sides.
        This evidence is local to the T, never a replacement line mask.
        """
        i = an.ctrl_idx
        if frame is None or an.mat_v is None:
            return None
        line = cfg["line"]
        blur = line.get("blur")
        src = cv2.GaussianBlur(frame, (blur, blur), 0) if blur else frame
        ys = [row[0] for row in an.rows]
        hsv = cv2.cvtColor(src[ys], cv2.COLOR_BGR2HSV)
        black = an.line_mask[ys] != 0
        neutral = black | (hsv[:, :, 1] < line["s_max"])
        tape = black | (neutral & (hsv[:, :, 2] < an.mat_v))
        hits = []
        gap = cfg["tee"].get("join_gap_k", 0.) * width
        for j in range(i if starting else len(ys)-1, -1, -1):
            # Once the T is established a highlight may divide a wing away
            # from its axis. Keep requiring a dark axis and two black arms.
            surface = tape[j] if starting else neutral[j]
            if not tape[j, int(x)]:
                if starting:
                    break
                continue
            runs = TeeTracker._join(_runs(surface, line["gap_close_px"]), gap)
            span = next(((a, b) for a, b in runs
                         if a <= x <= b), None)
            if not span:
                if starting:
                    break
                continue
            a, b = span
            if starting and j == i and b-a+1 > 2*width:
                return None
            if b-a+1 >= cfg["tee"]["width_k"]*width and a+width <= x <= b-width:
                # The dark arms can extend beyond the neutral centre where
                # the tape meets the edge of the coloured patch.
                runs = an.raw[j]
                if (any(l <= x-width and h >= a for l, h in runs)
                        and any(h >= x+width and l <= b for l, h in runs)):
                    hits.append(j)
        if hits and hits[0]-hits[-1]+1 == len(hits):
            if starting and not cls._axis_visible(an, line, src, x, hits[0]):
                return None
            return hits[-1], hits[0]
        return None

    def _track(self, band, dt, timeout):
        """Track the same bar towards the camera, independently of wheel commands."""
        if band is None:
            if self.phase != "approach" or self.previous is None:
                return "band"
            self.misses += 1
            self.stalled_s += dt
            self.crossed, self.pivot_at = 0, None
            return "band" if self.stalled_s >= timeout else None
        top, bottom = band
        if self.previous and top > self.previous[1] + 1:
            return "discontinuous"
        if bottom < self.furthest_top:
            return "reversal"
        self.misses = 0
        self.previous = band
        self.furthest_top = max(self.furthest_top, top)
        # Jitter between two rows must not keep a stationary target alive.
        if top + bottom > self.closest:
            self.closest = top + bottom
            self.stalled_s = 0.0
        elif self.phase == "approach":
            self.stalled_s += dt
            if self.stalled_s >= timeout:
                return "stalled"
        return None

    def _guide(self, r, an, mode, target=None):
        if mode != self.guidance:
            r.log.log("note", r._odo(), msg="spur_guide", guide=mode,
                      band=self.previous, misses=self.misses, x=r.follow.last_x,
                      target=target, ctrl=an.ctrl_idx, runs=an.raw[an.ctrl_idx:])
            self.guidance = mode
        if target is None:
            r.follow.prev_err = None

    def _stem(self, r, an, dt):
        """Only commit a stem compatible with the last accepted stem.

        A fragment on the steering row can belong to the transverse bar.
        Continue looking towards the vehicle *before* changing the reference.
        """
        x = r.follow.last_x
        minimum = r.cfg["follow"].get("min_w_k", .3) * self.width
        edge = r.cfg["follow"].get("edge_frac", .3) * an.w
        reason = "no_stem"
        for runs in an.raw[an.ctrl_idx:]:
            targets = []
            for left, right in runs:
                center = (left + right) / 2.
                if not minimum <= right - left + 1 <= 2 * self.width:
                    continue
                if not edge <= center <= an.w - edge:
                    reason = "edge"
                elif abs(center - x) <= self.width / 2.:
                    targets.append(center)
            if len(targets) == 1:
                target = targets[0]
                self._guide(r, an, "stem", target)
                r.follow.last_x, r.follow.missed = target, 0
                return r.follow.command(target, an.w, dt)
            if targets:
                reason = "ambiguous"
        # No steering on old data. _track bounds both loss and lack of progress.
        self._guide(r, an, reason)
        return 0.0, 0.0

    @staticmethod
    def _abort(r, reason):
        r._finish("spur_start_" + reason)
        return 0.0, 0.0

    def step(self, r, an, dt, frame=None):
        """Ready -> visual approach -> camera/axle offset -> mapped pivot."""
        cmd = self._advance(r, an, dt, frame)
        if any(cmd):
            r._integrate(cmd[0], cmd[1], dt)
        return cmd

    def _advance(self, r, an, dt, frame):
        cfg = r.cfg
        need = max(3, cfg["junction"]["confirm_frames"])
        r.t += dt
        if (not self.edge or self.edge not in r.ex.allowed or not self.side
                or r.ex._target_i is None or r.ex._target_i < 2 or not 0 < r.ctrl_ahead < float("inf")
                or not 0 < r.speed_mm_s < float("inf")):
            return self._abort(r, "route")
        if not 0 < dt < .2:
            return self._abort(r, "timeout")
        colors = [c for c, f in an.patch_fracs.items() if f >= cfg["patch"]["on_frac"]]
        if self.phase == "ready":
            return self._ready(r, an, dt, frame, colors, need)
        if colors and max(an.patch_fracs, key=an.patch_fracs.get) != self.color:
            return self._abort(r, "color")
        if self.phase == "offset":
            self.coast_s += dt
            if self.coast_s >= cfg["follow"]["search_timeout_s"]:
                return self._abort(r, "timeout")
            if r.odo >= self.pivot_at:
                return self._pivot(r)
            return self._straight(r, an, "offset")
        return self._approach(r, an, dt, frame, need)

    @classmethod
    def _direct_stem(cls, an, cfg, frame, x, bottom):
        """Require a dark connection at the bar and a continuous stem below."""
        i = an.ctrl_idx
        rows = an.raw_all[bottom+1:i+1]
        if not rows or not any(a <= x <= b for a, b in rows[0]):
            return False
        if all(any(a <= x <= b for a, b in row) for row in rows[1:]):
            return True
        # A faint stripe can drop out of the black mask. Verify the entire
        # intervening axis against the mat, without filling any missing pixels.
        if frame is None or an.mat_v is None:
            return False
        line = cfg["line"]
        blur = line.get("blur")
        src = cv2.GaussianBlur(frame, (blur, blur), 0) if blur else frame
        return cls._axis_visible(an, line, src, x, bottom)

    @staticmethod
    def _start_rows(an, cfg, x):
        """Verify one missing bottom sample while stationary, never steer on it."""
        near = an.raw[an.ctrl_idx:]
        hsv = getattr(an, "hsv", None)
        if (hsv is None or len(near) < 4 or near[-1] or an.raw_all[-1]
                or getattr(an, "dropped_sides", None)
                or any(len(row) != 1 for row in near[:-1])):
            return near
        a, b = near[0][0]
        width = b - a + 1
        low, high = .75 * width, 1.35 * width
        if abs(x - an.w / 2.) > width or any(
                not (l <= x <= r and low <= r-l+1 <= high) for (l, r), in near[:-1]):
            return near

        # The colour of a reflective stripe can still distinguish it from
        # the patch. Require real support through the entire last interval.
        first, last = an.rows[-2][0], an.rows[-1][0]
        if not 0 <= first < last < hsv.shape[0]:
            return near
        sat = cfg["patch"]["s_min"]
        neutral = min(cfg["line"]["s_max"], sat)
        for row in hsv[first:last+1]:
            spans = [(l, r) for l, r in _runs(row[:, 1] < neutral, 0)
                     if r-l+1 >= .6 * width]
            if len(spans) != 1:
                return near
            l, r = spans[0]
            half = (r-l+1) // 2
            if (not low <= r-l+1 <= high or abs(.5*(l+r) - x) > width/4.
                    or l > x-width/4. or r < x+width/4.
                    or not half or l < half or r+half >= an.w):
                return near
            core = row[l:r+1, 1:]
            left = row[l-half:l, 1:]
            right = row[r+1:r+1+half, 1:]
            s, v = np.median(core, axis=0)
            for flank in (left, right):
                fs, fv = np.median(flank, axis=0)
                if fs < sat or s >= .6 * fs or v >= .9 * fv:
                    return near
        return near[:-1] + [[(l, r)]]

    @staticmethod
    def _near_stem(near, x, direct):
        """Return the visible stem width and any dropout that requires a wait.

        A direct bar has its own dark connection to the stem. There a
        clipped edge may still overlap the control stripe. The surface
        path requires the actual axis on every row. Never join fragments
        to authorize motion, even if they fit inside one tape footprint.
        """
        if len(near) < 2 or len(near[0]) != 1:
            return None, None
        left, right = near[0][0]
        intact = [row[0] for row in near if len(row) == 1 and row[0][0] <= x <= row[0][1]]
        if not left <= x <= right:
            return None, None
        width = float(max(b-a+1 for a, b in intact))
        core = max(1, (right-left+1) // 4)
        previous = left, right
        split = False
        fault = None
        for row in near[1:]:
            if len(row) == 1:
                a, b = row[0]
            elif len(row) == 2 and not split:
                split = True
                (a, b), (c, d) = row
                span = d-a+1
                if not (a <= x <= d and span <= 1.5*width and c-b-1 <= .3*span):
                    return None, None
                # Only an already connected, directly visible T may ignore
                # an off-axis fleck. The middle half of the control stripe
                # must be visible in ONE run, independent of the fleck.
                if c <= x:
                    (a, b), (c, d) = row[1], row[0]
                if not (direct and a <= x-core and x+core <= b and d-c < b-a):
                    fault = "split"
            else:
                return None, None
            if max(a, previous[0]) > min(b, previous[1]):
                return None, None
            previous = a, b
            if not a <= x <= b:
                if max(a-x, x-b) > width / 3.:
                    return None, None
                if not direct or a > right or b < left:
                    fault = fault or "clipped"
        return width, fault

    @staticmethod
    def _upper_band(an, cfg, x, width):
        """A crossbar can be just above the first scan row while stationary."""
        hsv = getattr(an, "hsv", None)
        if hsv is None or an.mat_v is None or an.ctrl_idx < 1:
            return None
        top = an.rows[0][0]
        step = an.rows[1][0] - top
        if step < 2 or top < step:
            return None
        # Require a connected stem all the way to the upper sample, including
        # the pixels between the original scan rows. Do not move the drive ROI.
        start, end, col = top - step, an.rows[an.ctrl_idx][0] + 1, int(x)
        line = cfg["line"]
        axis = hsv[start:end, col]
        visible = (axis[:, 1] < line["s_max"]) & (axis[:, 2] < an.mat_v)
        if not (visible | (an.line_mask[start:end, col] != 0)).all():
            return None
        for y in (end - 1, start, start + step // 2):
            dark = an.line_mask[y] != 0
            tape = dark | ((hsv[y, :, 1] < line["s_max"]) & (hsv[y, :, 2] < an.mat_v))
            span = next(((a, b) for a, b in _runs(tape, line["gap_close_px"])
                         if a <= x <= b), None)
            if not span:
                return None
            a, b = span
            if y == end - 1:
                if b-a+1 > 2*width:
                    return None
                continue
            if b-a+1 < cfg["tee"]["width_k"]*width or a > x-width or b < x+width:
                return None
            for wing in (dark[a:int(x-width)], dark[int(x+width):b+1]):
                if not any(h-l+1 >= width/2. for l, h in _runs(wing, 0)):
                    return None
        # Both samples are in the outermost scan interval. The vehicle must
        # still observe the actual crossing before it can pivot.
        return 0, 0

    def _wait_ready(self, r, an, reason, band=None):
        """Stay stopped. A new streak must fit within the original deadline."""
        if self.count or self.wait_reason != reason:
            r.log.log("note", r._odo(), msg="spur_start_wait", reason=reason,
                      frames=self.count, ctrl=an.ctrl_idx, runs=an.raw[an.ctrl_idx:], band=band)
        self.wait_reason = reason
        self.reset_confirmation()
        r.steering_trace = dict(reason="spur_start_" + reason, uncertain=True)
        return 0.0, 0.0

    def _ready(self, r, an, dt, frame, colors, need):
        cfg, i = r.cfg, an.ctrl_idx
        self.ready_s += dt
        timeout = cfg["follow"]["lost_timeout_s"]
        if self.ready_s >= timeout:
            wrong = colors and max(an.patch_fracs, key=an.patch_fracs.get) != self.color
            return self._abort(r, "color" if wrong else "alignment")
        if colors != [self.color]:
            return self._wait_ready(r, an, "color" if colors else "no_patch")
        if len(an.rows[i][1]) != 1:
            return self._wait_ready(r, an, "control")
        x, width = an.rows[i][1][0], an.widths[i][0]
        band = self.band(an, cfg, x, width)
        direct = (not self.surface and band and band[1] < i and abs(x-an.w/2.) <= width
                  and self._direct_stem(an, cfg, frame, x, band[1]))
        footprint, fault = self._near_stem(self._start_rows(an, cfg, x), x, direct)
        if not footprint:
            return self._wait_ready(r, an, "stem", band)
        if not direct:
            width = footprint
            band = self._surface_band(an, cfg, frame, x, width, True)
            if not band and frame is not None:
                band = self._upper_band(an, cfg, x, width)
            if not band:
                return self._wait_ready(r, an, "band")
            if abs(x-an.w/2.) > width:
                return self._wait_ready(r, an, "off_axis", band)
            self.surface = True
        if fault:
            return self._wait_ready(r, an, fault, band)
        if self.ready_axis is None:
            self.ready_axis = x, width
        x0, width0 = self.ready_axis
        if abs(x-x0) > .5*max(width, width0):
            return self._wait_ready(r, an, "axis_jump", band)
        self.width, self.band_source = width, "surface" if self.surface else "direct"
        fault = self._track(band, dt, timeout)
        if fault:
            return self._wait_ready(r, an, fault, band)
        self.count += 1
        if self.count < need:
            return 0.0, 0.0
        self.phase = "approach"
        r.follow.last_x = x
        r.follow.prev_err = None
        r.log.log("note", r._odo(), msg="spur_start", frames=self.count, band=band,
                  source=self.band_source, width=width, x=x)
        return self._stem(r, an, dt)

    def _approach(self, r, an, dt, frame, need):
        cfg, i, x = r.cfg, an.ctrl_idx, r.follow.last_x
        before = self.band_source
        band = self._surface_band(an, cfg, frame, x, self.width, False) if self.surface else None
        if band:
            self.band_source = "surface"
        else:
            band, self.band_source = self.observe_band(
                an, cfg, x, self.width, frame, self.previous, self.furthest_top)
        fault = self._track(band, dt, cfg["follow"]["lost_timeout_s"])
        if self.band_source != before and before is not None:
            r.log.log("note", r._odo(), msg="spur_band", source=self.band_source,
                      band=band, x=x, width=self.width, ctrl=i,
                      runs=an.raw[i], cutoff=an.v_max)
        if fault:
            return self._abort(r, fault)
        if band is None:
            if self._can_follow_stem(an, x, need):
                return self._stem(r, an, dt)
            self._guide(r, an, "wait_band")
            return 0.0, 0.0

        top, bottom = band
        # Occlusion and crossing are different observations. The former
        # inhibits steering but cannot count towards the latter.
        if top + bottom < 2 * i:
            if self.crossed and bottom < i:
                return self._abort(r, "reversal")
            self.crossed, self.pivot_at = 0, None
            if bottom < i and not self._covers_stem(an, cfg, x, bottom, frame):
                return self._stem(r, an, dt)
            return self._straight(r, an, "overlap")

        if not self.crossed:
            self.pivot_at = r.odo + r.ctrl_ahead
        self.crossed += 1
        if self.crossed == need:
            self.phase = "offset"
            r.log.log("note", r._odo(), msg="spur_center", band=band,
                      at=self.pivot_at, frames=self.crossed)
        if r.odo >= self.pivot_at:
            if self.phase == "offset":
                return self._pivot(r)
            return 0.0, 0.0
        return self._straight(r, an, "crossing")

    def _covers_stem(self, an, cfg, x, bottom, frame):
        """Check the lower rim separately. It cannot advance the bar's centre."""
        i = an.ctrl_idx
        if bottom + 1 != i:
            return False
        if any(a <= x <= b and b-a+1 > 2*self.width for a, b in an.raw[i]):
            return True
        return self._wings(an, cfg, x, self.width, frame, i, rim=True) is not None

    def _straight(self, r, an, mode):
        self._guide(r, an, mode)
        v = r.cfg["follow"]["base_speed"]
        return v, v

    def _pivot(self, r):
        self.phase = r.state = "pivot"
        r.ex._route_advance(self.parent)
        r.ex.spur = dict(state="exiting", parent=self.parent, node=self.origin,
                         exit_hyps=[Hyp(self.edge, None, 0.0, self.parent)])
        r._piv = dict(t=0.0, away=False, n=0, side=self.side, kind="spur_out",
                      prefer=r.ex._near_branch(self.edge))
        r.log.log("note", r._odo(), msg="spur_out_pivot", dir=self.side,
                  exit=self.edge, confirmed=self.crossed)
        return 0.0, 0.0

    def pivot_fault(self, nav, side, dt):
        if self.phase != "pivot" or self.edge not in nav.allowed or side != self.side:
            return "spur_start_route"
        if not 0 < dt < .2:
            return "spur_start_timeout"
        return None


def mainline_at_exit(an, width=None):
    """Measure a longitudinal stripe, independent of the dark blob nearest the centre.

    Both edges must extend to the steering row. A reflection can erase that
    row from the binary mask, but the image must still show a darker core.
    The projection is strictly local to this frame, never a steering history.
    """
    i = an.ctrl_idx
    if i < 7:
        return None
    # Leave one row between the fit and the probe. Glare can clip the last
    # edge before it erases the steering row entirely.
    points = []
    for j in range(i-7, i-1):
        if len(an.raw[j]) != 1:
            continue
        a, b = an.raw[j][0]
        if a <= 1 or b >= an.w-2:
            continue
        if points and (a > points[-1][2] or b < points[-1][1]):
            return None
        points.append((an.rows[j][0], a, b))
    if len(points) < 5:
        return None
    widths = [b-a+1 for _, a, b in points]
    mean = sum(widths) / float(len(points))
    if max(widths) > 2*min(widths) or points[-1][0]-points[0][0] < .8*mean:
        return None
    y0 = sum(p[0] for p in points) / float(len(points))
    var = sum((y-y0)**2 for y, _, _ in points)
    if not var:
        return None
    y = an.rows[i][0]
    edges = []
    for k in (1, 2):
        mid = sum(p[k] for p in points) / float(len(points))
        slope = sum((p[0]-y0)*(p[k]-mid) for p in points) / var
        if any(abs(mid+slope*(p[0]-y0)-p[k]) > .15*mean for p in points):
            return None
        edges.append(mid+slope*(y-y0))
    x, w = sum(edges)/2., edges[1]-edges[0]+1.
    if not .65*mean <= w <= 1.65*mean or not 0 < w < an.w/3.:
        return None
    if width and not .55*width <= w <= 1.8*width:
        return None
    # Glare can narrow or erase a stripe. A band which flares out between
    # the fit and the probe contradicts that fit, even with a dark core.
    for a, b in an.raw[i-1]:
        if a <= edges[1] and b >= edges[0] and b-a+1 > 1.5*max(mean, w):
            return None
    runs = an.raw[i]
    if len(runs) > 1:
        return None
    if runs:
        a, b = runs[0]
        if b < edges[0] or a > edges[1] or b-a+1 > 1.5*w:
            return None
        if abs((a+b)/2.-x) <= .2*w and b-a+1 >= .65*w:
            return (a+b)/2.
    hsv = getattr(an, "hsv", None)
    if hsv is None or x-w < 0 or x+w >= an.w:
        return None
    strip = hsv[y-1:y+2, :, 2]
    core = strip[:, int(x-.25*w):int(x+.25*w)]
    left = strip[:, int(x-w):int(x-.65*w)]
    right = strip[:, int(x+.65*w):int(x+w)]
    if (core.size and left.size and right.size
            and np.median(core) < .8*min(np.median(left), np.median(right))):
        return x
    return None
