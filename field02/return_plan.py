"""Offline N03 → N06 outer-loop plan for the physical-2 team navigator.

Only use this plan for an independently confirmed west-facing N03 departure
with the red patch already behind the camera. No hardware or drive commands.
Route completion is a sequence of observations, never proof of a physical stop.
"""
from agv.nav import NavMap, Navigator
from agv.tools import drive_02


ROUTE_06 = ('N03', 'N02', 'N07', 'N01', 'J02', 'J03', 'N04', 'N05', 'N08', 'N06')
EDGES_06 = ('E10', 'E11', 'E12', 'E1', 'E2', 'E3', 'E4', 'E5', 'E6')
COLORS_06 = ('blue', 'pink', 'orange', 'purple', 'green', 'skyblue', 'yellow')
_PATCHES = ('N02', 'N07', 'N01', 'N04', 'N05', 'N08', 'N06')
_LENGTHS = (361.5, 462.8, 574.3, 400.7, 398.4, 0., 352.7, 495.9, 601.)
# The navigator reports the *next* edge even after observing the destination.
_HEADINGS = dict(zip(EDGES_06 + ('E7',), zip(ROUTE_06, ROUTE_06[1:] + ('J06',))))


def _require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def validate_map(graph):
    """Check the exact v3 corridor and return its nominal length in mm."""
    _require(graph.map_id == 'mat_ssafy_v3' and type(graph.version) is int
             and graph.version == 0, 'wrong return map')
    for node, color in zip(('N03',) + _PATCHES, ('red',) + COLORS_06):
        patch = graph.nodes.get(node, {})
        _require(patch.get('kind') == 'patch' and patch.get('color') == color
                 and graph.by_color.get(color) == node and not patch.get('crossing')
                 and graph.spur_side_at(node, 'f') == 'left', 'unexpected patch ' + node)
    _require(graph.nodes.get('J02', {}).get('kind') == 'split'
             and graph.branches_seen('J02', 'f') == {'left': 'E2', 'right': 'E13'}
             and graph.nodes.get('J03', {}).get('kind') == 'merge'
             and graph.nodes['J03']['inputs'].get('left') == 'E2',
             'wrong outer branch')
    for key, (start, end) in _HEADINGS.items():
        edge = graph.edges.get(key, {})
        _require(edge.get('from') == start and edge.get('to') == end
                 and edge.get('dir') == 'f' and edge.get('spur') is False,
                 'wrong direction or connection ' + key)
    # J03 merges into the purple patch. The team map encodes E3 as zero mm.
    lengths = tuple(graph.edges[key]['len'] for key in EDGES_06)
    _require(lengths == _LENGTHS and graph.route_edges(ROUTE_06) == set(EDGES_06),
             'changed return geometry')
    return round(sum(lengths), 1)


def check_route(nav):
    """Check route identity and the current forward edge without consuming stops."""
    where = nav.where() or {}
    edge = where.get('edge')
    # Navigator._request_stop clears target for the final patch. Only the
    # committed N06 observation may have this state, not an early prediction.
    active = nav.target == 'N06' and nav.at_node is None and edge != 'E7'
    stopping = nav.target is None and nav.at_node == 'N06' and edge == 'E7'
    _require(nav.route == list(ROUTE_06) and nav.allowed == set(EDGES_06)
             and nav.final == 'N06' and (active or stopping) and not nav.relocalized
             and nav.spur is None, 'return route changed')
    _require(where.get('dir') == 'fwd' and where.get('candidates') == 1
             and edge in _HEADINGS, 'ambiguous or reversed return')
    start, end = _HEADINGS[edge]
    # start='N02' seeds the incoming E10, without forging an N03 observation.
    expected = None if edge == 'E10' else start
    _require(where.get('last_node') == expected and where.get('next_node') == end,
             'inconsistent return position')
    return edge


def make_navigator(cfg, graph=None):
    """Select the outer loop explicitly. A free goal can choose a U-turn."""
    patch = cfg['patch']
    _require(cfg['robot']['id'] == 'physical-2' and patch.get('stop_on_exit') is True
             and patch['length_mm'] == 150 and patch.get('exit_offset_mm') == 75,
             'physical-2 visual stop profile required')
    graph = NavMap.load(drive_02.MAP) if graph is None else graph
    validate_map(graph)
    nav = Navigator(graph, start='N02', start_dir='f',
                    stop_offset_mm=patch['length_mm'] / 2.)
    nav.set_route(list(ROUTE_06))
    _require(check_route(nav) == 'E10', 'wrong first observation')
    return nav


class ReturnProgress:
    """Consume each committed team route event once, in log order.

    After each frame, call check(nav) after consuming all of that frame's
    patch/split/merge/tee/cross events. A rejected observation stays rejected.
    """
    def __init__(self):
        self.colors = 0
        self.split = False
        self.merge = False
        self.blocked = False

    @property
    def complete(self):
        return not self.blocked and self.split and self.colors == len(COLORS_06)

    def _accept(self, ok, reason):
        if self.blocked or not ok:
            self.blocked = True
            raise RuntimeError(reason)

    def observe(self, kind, color=None, choice=None, side=None):
        if kind == 'patch':
            self._accept(self.colors < len(COLORS_06) and color == COLORS_06[self.colors]
                         and (self.colors < 3 or self.split), 'unexpected return patch')
            self.colors += 1
        elif kind == 'split':
            self._accept(self.colors == 3 and not self.split and choice == 'left',
                         'expected only J02 left through branch')
            self.split = True
        elif kind == 'merge':
            # The buffered J03 merge can precede, follow, or be hidden by N04.
            self._accept(self.split and not self.merge and self.colors in (3, 4),
                         'unexpected return merge')
            self.merge = True
        elif kind == 'tee':
            # A shelf tee is incidental. It never advances the route.
            self._accept(side == 'left' and choice is None, 'unexpected shelf branch')
        else:
            self._accept(False, 'unexpected return event')

    def observe_event(self, event):
        self._accept(event.get('cmd') in (None, event.get('choice')),
                     'observed split does not match selected branch')
        self.observe(event['type'], event.get('color'), event.get('choice'), event.get('side'))

    def check(self, nav):
        """Cross-check observed progress against the navigator after each frame."""
        try:
            edge = check_route(nav)
        except RuntimeError:
            self.blocked = True
            raise
        node = _PATCHES[self.colors - 1] if self.colors else 'N03'
        if self.colors == 3 and self.split:
            node = 'J03' if self.merge else 'J02'
        self._accept(_HEADINGS[edge][0] == node, 'return waypoint skipped or reversed')
        return edge
