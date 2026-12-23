"""Check ordered eastbound observations on the physical-2 mainline only.

Start on E10 heading toward red N03, before passing it. The caller must
distinguish the left branch at J07 from the right shelf tees. This helper
neither detects junctions nor verifies a physical arrival or stop.
"""
import math

from agv.nav import NavMap, Navigator
from agv.tools import drive_02


class EastPlan:
    # E10~r is the approach. E6~r is Navigator's look-ahead at the final
    # patch, never a release to N08. Neither belongs to the commanded route.
    _nodes = ('N03', 'J07', 'J06', 'N06')
    _edges = ('E10~r', 'E9~r', 'E8~r', 'E7~r', 'E6~r')

    def __init__(self, cfg):
        if cfg['robot']['id'] != 'physical-2' or cfg['patch']['length_mm'] != 150:
            raise RuntimeError('unexpected eastbound profile')
        graph = NavMap.load(drive_02.MAP)
        if (graph.map_id != 'mat_ssafy_v3' or graph.version != 0
                or graph.by_color.get('red') != 'N03' or graph.by_color.get('yellow') != 'N06'
                or any(graph.spur_side_at(n, 'r') != 'right' for n in ('N03', 'N06'))
                or graph.kind_seen('J07', 'r') != 'split' or graph.kind_seen('J06', 'r') != 'merge'
                or graph.branches_seen('J07', 'r') != {'right': 'E8~r', 'left': 'E13~r'}):
            raise RuntimeError('unexpected eastbound map')
        nodes = ('N02',) + self._nodes + ('N08',)
        for edge, a, b in zip(self._edges, nodes, nodes[1:]):
            e = graph.edges.get(edge, {})
            if (e.get('from'), e.get('to'), e.get('dir'), e.get('spur')) != (a, b, 'r', False):
                raise RuntimeError('unexpected eastbound edge')
        self.nav = Navigator(graph, start='N03', start_dir='r', stop_offset_mm=75.)
        self.nav.set_route(list(self._nodes), 'N06')
        self._index = 0
        self._mm = 0.
        self.blocked = False
        self._check()

    @property
    def complete(self):
        return not self.blocked and self._index == len(self._nodes)

    def _check(self):
        nav, i = self.nav, self._index
        where = nav.where() or {}
        final = i == len(self._nodes)
        stop = nav.pop_stop()
        if (nav.route != list(self._nodes) or nav.allowed != set(self._edges[1:4])
                or nav.final != 'N06' or nav.relocalized or nav.spur is not None
                or where.get('candidates') != 1 or where.get('dir') != 'rev'
                or where.get('edge') != self._edges[i]
                or where.get('last_node') != (self._nodes[i-1] if i else None)
                or where.get('next_node') != ('N08' if final else self._nodes[i])):
            raise RuntimeError('ambiguous or off-route eastbound observation')
        if final:
            if (nav.at_node != 'N06' or nav.target is not None or not stop
                    or stop.get('node') != 'N06' or stop.get('reason') != 'nav_arrived'):
                raise RuntimeError('missing N06 destination observation')
        elif nav.at_node is not None or nav.target != 'N06' or stop is not None:
            raise RuntimeError('unexpected eastbound stop or turn')

    def _advance(self, index, mm):
        if self.blocked:
            raise RuntimeError('eastbound plan blocked')
        self.blocked = True  # A failed observation cannot be retried on this plan.
        if (self._index != index or type(mm) not in (float, int) or not math.isfinite(mm)
                or mm < self._mm or (index >= 2 and mm == self._mm)):
            raise RuntimeError('unexpected eastbound event or distance')
        self._check()
        if index == 1:
            side = self.nav.choose_split(mm)
            if side != 'right':
                raise RuntimeError('J07 straight branch not selected')
            self.nav.on_split(side, mm)
        elif index == 2:
            self.nav.on_merge(mm)
        else:
            self.nav.on_patch('red' if index == 0 else 'yellow', mm)
        self._index += 1
        self._check()
        self._mm = mm
        self.blocked = False

    def red(self, traveled_mm):
        self._advance(0, traveled_mm)
        return 'E9~r'

    def split(self, traveled_mm):
        self._advance(1, traveled_mm)
        return 'right'

    def merge(self, traveled_mm):
        self._advance(2, traveled_mm)
        return 'E7~r'

    def yellow(self, traveled_mm):
        self._advance(3, traveled_mm)
        return 'N06'
