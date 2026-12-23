"""Mapped empty drives. Mainline tracking ported from agv075 physical-2 2045c939.

Only the team steering and through-patch policy are overlaid. The installed
runner owns turns, odometry, target offsets, braking and disconnect handling.
"""
from agv.linecam import Follower
from agv.nav import Navigator
from agv.runner import ExploreRunner
if __name__ != '__main__':
    from .team_continuity import LineMemory


class TeamNavigator(Navigator):
    def through_patch(self, color):
        """Current visit's (node, outgoing edge, unused spur side), in travel coordinates.

        Never infer a visit from distance, the destination alone or a deferred
        patch. The outgoing edge can lead directly to another real junction.
        """
        if (not color or not self.route or self.spur or self._target_i is None
                or not 0 <= self._route_pos < self._target_i):
            return None
        node = self.route[self._route_pos]
        if self.m.by_color.get(color) != node or self.m.nodes[node]["crossing"]:
            return None
        loc = self.where()
        if (not loc or not loc["known"] or loc["candidates"] != 1
                or loc["last_node"] != node):
            return None
        edge = self.m.edges[loc["edge"]]
        if (edge.get("spur") or edge["from"] != node
                or edge["to"] != self.route[self._route_pos + 1]):
            return None
        side = self.m.spur_side_at(node, edge["dir"])
        return (node, loc["edge"], side) if side else None


class TeamFollower(Follower):
    through_side = None

    def __init__(self, cfg):
        super().__init__(cfg, mapping=False)
        self.track = LineMemory()
        self.reset_corner()

    def reset_corner(self):
        self._edge = self._exit = None
        self.track.reset()
        self._choice = None
        self.switched = self.uncertain = False
        self._scale = 1.0

    def target(self, an, choice=None, lw=None, near_only=False):
        """Keep map constraints on steering only. A confirmed branch takes priority."""
        through_side = self.through_side
        old, before = self.last_x, self.track.side
        self._scale = 1.0
        self.uncertain = False
        self.switched = choice != self._choice
        self._choice = choice
        if choice or self.mapping or near_only:
            through_side = None
        if not through_side:
            if before:
                self.track.reset()
            x = super().target(an, choice, lw, near_only)
        else:
            self._edge = self._exit = None
            if old is None:
                self.last_x = an.w / 2.
            minimum = (lw or 0.) * self.c.get("min_w_k", .3)
            x = self.track.select(an, minimum, self.last_x, self._ok, through_side, lw)
            if x is None:
                self.uncertain = True
                self.prev_err = None
                self.reacquiring = True  # a lost mainline must not coast
                self.missed += 1
                self.last_x = old
                return None
            self.last_x, self.missed, self.reacquiring = x, 0, False
        if not self.mapping and x is not None and old is not None:
            # A reference change is not lateral velocity. Reduce both
            # tracks together for a displacement larger than a tape width.
            shift = abs(x-old)
            if lw and shift > lw and (through_side or before) and not choice and not near_only:
                self.switched = self.uncertain = True
                self._scale = lw / shift
            if self.switched or before != through_side:
                self.prev_err = None
        return x

    def command(self, x, w, dt):
        left, right = super().command(x, w, dt)
        return self._scale * left, self._scale * right


class TeamRunner(ExploreRunner):
    def __init__(self, cfg, *args, **kwargs):
        super().__init__(cfg, *args, **kwargs)
        self.follow = TeamFollower(cfg)
        self._through_visit = None

    def _through_patch(self):
        """Only a confirmed through visit can exclude a shelf arm from steering."""
        through = getattr(self.ex, "through_patch", None)
        if (not through or self.mode != "drive" or self.state != "follow"
                or self.choice or self.crossing or self.v_plan or self._stop_req
                or getattr(self.ex, "departure", None) is not None):
            return None
        return through(self.patch.active)

    def _steering_visit(self):
        """Keep the outgoing track until a single continuous line takes over."""
        intent = self._through_patch()
        if intent:
            if self._through_visit and intent != self._through_visit:
                self.follow.track.reset()
                self.follow.prev_err = None
            return intent, False
        # Losing colour alone does not establish that we are clear of a tee.
        # Any explicit manoeuvre or a new observation ends this handoff.
        if (self._through_visit and self.follow.track.side and not self.patch.active
                and not self.choice and not self.crossing and not self.v_plan
                and not self._stop_req and self.state == "follow"):
            return self._through_visit, True
        return None, False

    def _drive(self, an, dt):
        visit, handoff = self._steering_visit()
        if self._patch_exit is not None or getattr(self.ex, "departure", None) is not None:
            visit = None
        self._through_visit = visit
        if visit:
            self.search_side = None
            self.follow.through_side = visit[2]
        try:
            command = super()._drive(an, dt)
        finally:
            self.follow.through_side = None
        if handoff and not self.follow.missed and not self.follow.track.excluded:
            self._through_visit = None
        return command
