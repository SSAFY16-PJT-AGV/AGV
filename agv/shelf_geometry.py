"""Shelf plan in millimetres. No camera, servo SDK or numerical dependencies.

The shelf origin is the middle of the front at zero yaw. +x points into
the shelf, +y left. A radial shelf's centre of curvature is (-r, 0).
"""
from collections import namedtuple
import math


class SlotFrame(namedtuple('SlotFrame', 'x y yaw_deg')):
    __slots__ = ()

    def point(self, depth=0., lateral=0.):
        """Local depth and leftward offset from this face, in shelf coordinates."""
        a = math.radians(self.yaw_deg)
        c, s = math.cos(a), math.sin(a)
        return self.x + c * depth - s * lateral, self.y + s * depth + c * lateral

    def project(self, x, y):
        a = math.radians(self.yaw_deg)
        c, s = math.cos(a), math.sin(a)
        dx, dy = x - self.x, y - self.y
        return c * dx + s * dy, -s * dx + c * dy


class Arc(namedtuple('Arc', 'front_radius_mm target_radius_mm height_mm face_width_mm angles_deg')):
    __slots__ = ()

    def frame(self, slot):
        if type(slot) is not int or not 1 <= slot <= len(self.angles_deg):
            raise ValueError('invalid arc slot')
        yaw = self.angles_deg[slot - 1]
        a = math.radians(yaw)
        r = self.front_radius_mm
        return SlotFrame(r * (math.cos(a) - 1.), r * math.sin(a), yaw)

    def as_dict(self):
        return dict(self._asdict(), angles_deg=list(self.angles_deg))


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('expected finite shelf measurement')
    return float(value)


def load_arcs(shelf_config, map_ref, shelf_ids):
    """Validate the whole selected plan before allowing any slot on it."""
    plans = shelf_config.get('map_arcs', {})
    if not isinstance(plans, dict):
        raise ValueError('invalid shelf map_arcs')
    groups = plans.get(map_ref, [])
    if not isinstance(groups, list):
        raise ValueError('invalid arc plan')
    arcs = {}
    for spec in groups:
        if (not isinstance(spec, dict) or set(spec) != set(Arc._fields) | {'shelves'}
                or not isinstance(spec['shelves'], list) or not spec['shelves']
                or not isinstance(spec['angles_deg'], list) or not spec['angles_deg']):
            raise ValueError('invalid arc definition')
        angles = tuple(_number(a) for a in spec['angles_deg'])
        arc = Arc(_number(spec['front_radius_mm']), _number(spec['target_radius_mm']),
                  _number(spec['height_mm']), _number(spec['face_width_mm']), angles)
        if (not 0 < arc.front_radius_mm < arc.target_radius_mm or arc.height_mm <= 0
                or arc.face_width_mm <= 0 or not all(-90 < a < 90 for a in angles)
                or any(a <= b for a, b in zip(angles, angles[1:]))):
            raise ValueError('expected positive arc dimensions and left-to-right angles')
        for sid in spec['shelves']:
            if (not isinstance(sid, str) or sid in arcs or sid not in shelf_ids
                    or len(shelf_ids[sid]) != len(angles)):
                raise ValueError('arc shelves must be unique and match the slot list')
            arcs[sid] = arc
    return arcs
