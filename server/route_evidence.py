"""Match camera observations to directed branches without using odometry."""
from server.field_map_planner import plan_field_route


def _paths_to_patch(nav, start, patch, entry):
    """Enumerate directed continuations up to the first patch, including reverse travel."""
    outgoing = nav.next_edges(entry) if entry else nav.edges_out_of(start)
    stack = [(edge,) for edge in outgoing]
    while stack:
        path = stack.pop()
        node = nav.edges[path[-1]]['to']
        if nav.kind(node) == 'patch':
            if node == patch:
                yield path
            continue
        for edge in nav.next_edges(path[-1]):
            if edge not in path:
                stack.append(path + (edge,))


def _branches(nav, edges):
    for edge in edges:
        node = nav.edges[edge]['from']
        for side, branch in nav.branches_seen(node, nav.dir(edge)).items():
            if branch == edge:
                yield node, side


class RouteEvidence:
    """Independent of the vehicle's projected route index. Reset at each release."""

    def __init__(self, nav, path):
        self.nav = nav
        # On a spur the parent is observed during the initial three-frame check.
        self.path = path[1:] if nav.spur_parent(path[0]) else path
        self.anchor = 0
        self.last_id = 0
        self.entry = None
        self.conflict = False
        self.observed = []
        self.check = None
        self.location = None
        self.exit = None
        self._segment()

    @property
    def wrong_way(self):
        """A distinct unplanned exit or a uniquely identified off-route patch."""
        return bool(self.check and (
            self.check['verdict'] == 'off_route' or
            (self.check['verdict'] == 'mismatch_pending_patch' and self.exit is not None)))

    @property
    def waypoint(self):
        if self.conflict:
            return None
        if self.location:
            return self.location[0]
        if self.exit:
            return self.exit[0]
        return None

    def confirms(self, target, obs_id):
        if self.conflict or (obs_id is not None and self.last_id != obs_id):
            return False
        if self.nav.kind(target) == 'patch':
            return self.path[self.anchor] == target
        return True

    def _segment(self):
        nodes = self.path[self.anchor:]
        self.expected = []
        for a, b in zip(nodes, nodes[1:]):
            edges = [e for e in self.nav.edges_out_of(a) if self.nav.edges[e]['to'] == b]
            if len(edges) != 1:
                break
            self.expected.extend(_branches(self.nav, edges))
            if self.nav.kind(b) == 'patch':
                break

    def accept(self, msg):
        """Invalid, duplicate or out-of-order observations confer no authority."""
        number = msg.get('obs_id')
        if type(number) is not int or number <= self.last_id:
            return False
        kind = msg.get('type')
        if kind == 'patch':
            color = msg.get('color')
            nodes = [n for n, data in self.nav.nodes.items()
                     if data['kind'] == 'patch' and data['color'] == color and color]
            if len(nodes) != 1:
                return False
            self._patch(nodes[0])
        elif kind == 'split':
            if (type(msg.get('overlap')) is not bool or any(
                    msg.get(k) not in (None, 'left', 'right') for k in ('cmd','tracked','remaining'))):
                return False
            self._split(msg)
        elif kind == 'turn':
            if msg.get('cmd') not in ('left','right') or msg.get('kind') not in (
                    'spur_out', 'spur_in', 'uturn', 'recover', 'vee'):
                return False
            # A pivot and reacquisition are not proof of a particular exit.
            self.location = None
            self.exit = None
            self.entry = None
        else:
            return False
        self.last_id = number
        return True

    def _split(self, msg):
        index = len(self.observed)
        junction, expected = self.expected[index] if index < len(self.expected) else (None, None)
        tracked = msg.get('tracked')
        side = tracked if not msg['overlap'] and tracked == msg.get('remaining') else None
        verdict = 'unresolved'
        self.exit = None
        if side and expected:
            self.observed.append(side)
            verdict = ('match_pending_patch' if side == expected else 'mismatch_pending_patch')
            self.conflict |= side != expected
            # Only bind an exit when the vehicle also reports the same held
            # junction. Do not turn a choice alone into a new position.
            i = self.path.index(junction)
            if i > 0:
                incoming = [e for e in self.nav.edges_into(junction)
                            if self.nav.edges[e]['from'] == self.path[i-1]]
                if len(incoming) == 1:
                    entry = incoming[0]
                    depart = self.nav.branches_seen(junction, self.nav.dir(entry)).get(side)
                    if depart in self.nav.next_edges(entry):
                        self.exit = (junction, entry, depart)
        self.check = dict(verdict=verdict, junction=junction, expected=expected,
                          observed=side, cmd=msg.get('cmd'), overlap=msg['overlap'])
        self.location = None

    def _patch(self, node):
        self.exit = None
        origin = self.path[self.anchor]
        if origin == node:
            return
        paths = list(_paths_to_patch(self.nav, origin, node, self.entry))
        if len(paths) > 1 and self.observed:
            paths = [p for p in paths if [s for _, s in _branches(self.nav, p)] == self.observed]
        self.location = None
        if len(paths) != 1:
            self.conflict = True
            self.check = dict(verdict='unresolved', patch=node, origin=origin)
            return
        edges = paths[0]
        visits = [self.nav.edges[e]['to'] for e in edges]
        actual = list(_branches(self.nav, edges))
        ok = visits == self.path[self.anchor+1:self.anchor+1+len(visits)]
        self.location = (node, edges[-1])
        self.conflict = not ok
        self.check = dict(verdict='verified' if ok else 'off_route', origin=origin,
                          patch=node, entry=edges[-1], via=visits,
                          planned_branches=self.expected, actual_branches=actual,
                          tracked_branches=self.observed)
        if ok:
            self.entry = edges[-1]
            self.anchor += len(visits)
            self.observed = []
            self._segment()


def recovery_path(nav, map_id, node, entry, targets, depart=None):
    """Return a proposal only. A detected patch may still be ahead of the axle."""
    if entry not in nav.edges_into(node):
        raise ValueError('incorrect incoming edge')
    nodes, edges = [node], []
    if depart:
        if depart not in nav.next_edges(entry):
            raise ValueError('invalid branch exit')
        nodes.append(nav.edges[depart]['to'])
        edges.append(depart)
    for target in targets:
        if target == nodes[-1]:
            if edges:
                continue
            raise ValueError('requested stop needs independent arrival proof')
        leg = plan_field_route(nav.raw, map_ref=map_id, incoming_edge=edges[-1] if edges else entry,
                               goal=target)
        if not leg.edge_ids or leg.nodes[0] != nodes[-1]:
            raise ValueError('invalid recovery path')
        nodes.extend(leg.nodes[1:])
        edges.extend(leg.edge_ids)
    if not edges:
        raise ValueError('missing recovery destination')
    return dict(nodes=nodes, edge_ids=edges, targets=list(targets), entry=entry,
                uturn=edges[0] == nav.rev(entry), pending_patch=bool(depart), authorized=False)
