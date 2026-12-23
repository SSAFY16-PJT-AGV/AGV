"""Resolve one-based shelf positions and global slot IDs on the active map."""
import json
from pathlib import Path

from .shelf_geometry import load_arcs


def _shared_layout():
    path = Path(__file__).resolve().parent / 'config' / 'perception.json'
    try:
        shelf = json.loads(path.read_text(encoding='utf8'))['shelf']
        if not isinstance(shelf, dict):
            raise ValueError('invalid shared shelf configuration')
        return shelf
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError('cannot read shared shelf_ids') from exc


class SlotMap:
    """The ID order within each shelf defines its local slots, left to right."""

    def __init__(self, navmap, shelf_ids=None):
        from .link import map_ref_of
        self.map_ref = map_ref_of(navmap)
        self._nav = navmap
        layout = _shared_layout()
        if shelf_ids is None:
            shelf_ids = navmap.raw.get('shelf_ids', layout.get('shelf_ids'))
        if not isinstance(shelf_ids, dict) or not shelf_ids:
            raise ValueError('missing shelf_ids')
        self._slots = {}
        self._ids = {}
        for shelf, ids in shelf_ids.items():
            if (not isinstance(shelf, str) or not shelf or shelf.strip() != shelf or
                    not isinstance(ids, list) or not ids):
                raise ValueError('invalid shelf or slot list')
            for slot, number in enumerate(ids, 1):
                if type(number) is not int or number < 1 or number in self._ids:
                    raise ValueError('invalid or ambiguous global slot ID')
                self._slots[shelf, slot] = number
                self._ids[number] = (shelf, slot)
        self._shelves = {shelf: tuple(ids) for shelf, ids in shelf_ids.items()}
        # The station resolves route endpoints from the map. Only a vehicle
        # teaching or executing a pose needs the matching physical dimensions.
        self._layout = layout
        self._arcs = None

    def arc(self, shelf):
        if self._arcs is None:
            self._arcs = load_arcs(self._layout, self.map_ref, self._shelves)
        return self._arcs.get(shelf)

    def binding(self, shelf):
        """Snapshot of this physical location for the measured pose file."""
        stop = self.destination(shelf, 1)
        arc = self.arc(shelf)
        return dict(stop=stop, slot_ids=list(self._shelves[shelf]),
                    arc=arc.as_dict() if arc is not None else None)

    def destination(self, shelf, slot):
        if (not isinstance(shelf, str) or type(slot) is not int or
                (shelf, slot) not in self._slots):
            raise ValueError('unknown shelf or local slot')
        return self.shelf_stop(shelf)

    def shelf_stop(self, shelf):
        """Resolve a registered shelf's drive-in endpoint without selecting a slot."""
        if not isinstance(shelf, str) or shelf not in self._shelves:
            raise ValueError('unknown shelf')
        nav = self._nav
        stops = [e['to'] for e in nav.edges.values() if e['from'] == shelf and e['spur']]
        if len(stops) != 1 or nav.kind(shelf) not in ('patch', 'tee'):
            raise ValueError('missing or ambiguous shelf spur')
        stop = stops[0]
        # Check the raw map too. NavMap indexes by node/edge ID and omits role metadata.
        entries = [e for e in nav.raw['edges'] if e['to'] == stop]
        if (not isinstance(stop, str) or not stop or stop != stop.strip() or
                len(entries) != 1 or nav.spur_parent(stop) != shelf):
            raise ValueError('invalid or ambiguous shelf stop')
        parent, end = self._node(shelf), self._node(stop)
        spur = parent.get('spur')
        if ((isinstance(spur, dict) and spur.get('node', stop) != stop) or
                end.get('spur_of', shelf) != shelf):
            raise ValueError('shelf stop disagrees with map edges')
        return stop

    def _node(self, node_id):
        nodes = [n for n in self._nav.raw['nodes'] if n['id'] == node_id]
        if len(nodes) != 1:
            raise ValueError('missing or ambiguous shelf node')
        node = nodes[0]
        if any(str(node.get(k, '')).strip().lower().startswith('charg') for k in ('role', 'purpose')):
            raise ValueError('charging nodes cannot be shelf stops')
        return node

    def slot_id(self, shelf, slot):
        self.destination(shelf, slot)
        return self._slots[shelf, slot]

    def slot_of(self, slot_id):
        if type(slot_id) is not int or slot_id not in self._ids:
            raise ValueError('unknown global slot ID')
        location = self._ids[slot_id]
        self.destination(*location)
        return location
