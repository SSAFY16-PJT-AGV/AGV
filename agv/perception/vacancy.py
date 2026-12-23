"""Project the space a product would occupy into the current camera view.

A shelf face supplies the coordinate frame. Its visibility alone says
nothing about occupancy. Range measurements are Euclidean millimetres,
co-registered to the exact colour frame, never inferred from marker size.
"""
import math

import cv2
import numpy as np


# Interior samples avoid the shelf lip and box boundaries. At least one
# distinct image pixel per sample along both dimensions is required.
GRID = 16


def project_slot(layout, shelf, slot, origin, heading, top, cam, R_bc, t_bc):
    """Return image samples and the ray distance to the back of the slot."""
    frame = layout.frame(shelf, slot)
    arc = layout.arc(shelf)
    depth = arc.target_radius_mm - arc.front_radius_mm if arc else layout.place_x
    if not layout.objects or not 0 < depth < layout.depth:
        return None
    width = min(row[1][1] for row in layout.objects.values())
    height = min(row[1][2] for row in layout.objects.values())
    x, y = frame.point(depth)
    c, s = math.cos(heading), math.sin(heading)
    center = np.array([origin[0] + c*x - s*y, origin[1] + s*x + c*y, top])
    angle = heading + math.radians(frame.yaw_deg)
    inward = np.array([math.cos(angle), math.sin(angle), 0.])
    left = np.array([-inward[1], inward[0], 0.])
    horizontal, vertical = np.meshgrid(np.linspace(.32, -.32, GRID) * width,
                                       np.linspace(.78, .34, GRID) * height)
    rays = center - t_bc + horizontal.reshape(-1, 1) * left
    rays[:, 2] += vertical.ravel()
    pixels = cam.project(rays.dot(R_bc))
    distance = np.linalg.norm(rays, axis=1)
    w, h = cam.size
    if (not np.isfinite(pixels).all() or not np.isfinite(distance).all() or
            not np.all(rays.dot(inward) > 0.) or np.any(pixels < 1.) or
            np.any(pixels[:, 0] >= w-1) or np.any(pixels[:, 1] >= h-1)):
        return None
    grid = pixels.reshape(GRID, GRID, 2)
    if any(np.linalg.norm(np.diff(grid, axis=axis), axis=2).min() < 1. for axis in (0, 1)):
        return None
    back = distance * (1. + (layout.depth - depth) / rays.dot(inward))
    return pixels, back


def clear_range(ranges_mm, shape, projection):
    """Reject holes, clipped samples, invalid ranges, and any foreground hit."""
    if (not isinstance(ranges_mm, np.ndarray) or ranges_mm.shape != shape
            or ranges_mm.dtype.kind not in 'fui'):
        return False
    pixels, back = projection
    x, y = np.rint(pixels).astype(int).T
    measured = ranges_mm[y, x]
    return bool(np.all(np.isfinite(measured) & (measured > back)))


def overlaps(markers, pixels):
    """Even a label that could not be identified or located can occlude this slot."""
    low, high = pixels.min(0), pixels.max(0)
    for m in markers:
        corners = np.asarray(getattr(m, 'corners', None))
        if corners.shape != (4, 2) or not np.isfinite(corners).all():
            return True
        if np.all(corners.max(0) >= low) and np.all(corners.min(0) <= high):
            return True
    return False


def _quadrants(samples):
    tiles = samples.reshape(GRID, GRID)
    return [part for row in np.vsplit(tiles, 2) for part in np.hsplit(row, 2)]


def _textured(samples):
    return all(tile.std() >= 12. for tile in _quadrants(samples))


def sample_background(img, pixels, robot, layout, shelf, slot):
    """Same camera view and slot only. Never learn a background automatically."""
    if (not robot or not layout.map_ref or img.dtype != np.uint8 or
            (img.ndim != 2 and not (img.ndim == 3 and img.shape[2] == 3))):
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    grid = pixels.reshape(GRID, GRID, 2).astype(np.float32)
    values = cv2.remap(gray, grid, None, cv2.INTER_LINEAR).ravel()
    if not _textured(values):
        return None
    arc = layout.arc(shelf)
    return dict(robot=robot, map_id=layout.map_ref, shelf=shelf, slot=slot,
                slot_id=layout.shelves[shelf][slot - 1], size=list(gray.shape),
                geometry=arc.as_dict() if arc else [layout.slot_w, layout.depth, layout.height],
                corners=grid[[0, 0, -1, -1], [0, -1, -1, 0]].tolist(),
                samples=values.tolist())


def matches_reference(reference, current):
    """A changed perspective, textureless surface or partial occlusion is inconclusive."""
    if not isinstance(reference, dict) or current is None or reference.keys() != current.keys():
        return False
    for key, value in current.items():
        if key not in ('corners', 'samples'):
            if type(reference[key]) is not type(value) or reference[key] != value:
                return False
    samples = reference['samples']
    if (not isinstance(samples, list) or len(samples) != GRID ** 2 or
            not all(type(x) is int and 0 <= x <= 255 for x in samples)):
        return False
    try:
        corners = np.asarray(reference['corners'], dtype=float)
    except (TypeError, ValueError, OverflowError):
        return False
    if (corners.shape != (4, 2) or not np.isfinite(corners).all()
            or np.linalg.norm(corners - current['corners'], axis=1).max() > 3.):
        return False
    baseline = np.asarray(samples, dtype=float)
    delta = np.abs(baseline - current['samples'])
    return (_textured(baseline) and delta.mean() <= 8. and
            all(np.mean(tile > 20.) <= .05 for tile in _quadrants(delta)))
