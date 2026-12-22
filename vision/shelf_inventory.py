"""Calibrated fixed-camera observations of the team's four-slot shelves.

The slot markers anchor a fixed image calibration. A missing product marker
alone never means that a slot is empty. Empty requires a visible slot marker
and a match to the textured background of a known-empty reference frame.
"""
import argparse
import json
import math
from pathlib import Path
import re
import uuid


PRODUCTS = {30: 'milk', 31: 'tissue', 32: 'egg', 33: 'juice'}
SHELVES = {'N%02d' % i: tuple(range(4 * i - 3, 4 * i + 1)) for i in range(1, 7)}
_CAMERA_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z', re.ASCII)
UNKNOWN = ('unknown', None)
EMPTY = ('empty', None)


def _integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Invalid camera configuration: ' + name)
    return value


def _number(value, low, high, name):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError('Invalid camera configuration: ' + name)
    return float(value)


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _inside(bounds, roi):
    return roi[0] < bounds[0] and roi[1] < bounds[1] and bounds[2] < roi[2] and bounds[3] < roi[3]


def _marker_bounds(marker):
    import numpy as np
    corners = np.asarray(marker.corners, dtype=float).reshape(4, 2)
    return (float(corners[:, 0].min()), float(corners[:, 1].min()),
            float(corners[:, 0].max()), float(corners[:, 1].max()))


def _shortest_side(marker):
    import numpy as np
    corners = np.asarray(marker.corners, dtype=float).reshape(4, 2)
    return float(np.linalg.norm(corners - np.roll(corners, 1, axis=0), axis=1).min())


def _crop(frame, roi):
    x0, y0, x1, y1 = roi
    return frame[y0:y1, x0:x1]


def _quadrants(region):
    y, x = region.shape[0] // 2, region.shape[1] // 2
    return (region[:y, :x], region[:y, x:], region[y:, :x], region[y:, x:])


def _capture_time(captured_at):
    if type(captured_at) not in (int, float) or not math.isfinite(captured_at) or captured_at <= 0:
        raise ValueError('Invalid capture time')


def _read_color_image(path):
    """Read image bytes independently of OpenCV's filesystem path encoding."""
    import cv2
    import numpy as np

    try:
        encoded = np.frombuffer(Path(path).read_bytes(), dtype=np.uint8)
        return cv2.imdecode(encoded, cv2.IMREAD_COLOR) if encoded.size else None
    except (OSError, cv2.error):
        return None


def save_calibration_image(path, image):
    """Create a reference or preview once, including Windows Unicode paths."""
    import cv2

    path = Path(path)
    try:
        ok, encoded = cv2.imencode(path.suffix, image)
        if not ok:
            return False
        with path.open('xb') as output:
            output.write(encoded.tobytes())
        return True
    except (OSError, cv2.error):
        return False


def _read_calibration(path):
    path = Path(path)
    config = json.loads(path.read_text(encoding='utf-8-sig'))
    reference = config.get('empty_reference') if isinstance(config, dict) else None
    if not isinstance(reference, str) or not reference:
        raise ValueError('empty_reference must name a local known-empty reference image')
    image = _read_color_image(path.parent / reference)
    if image is None:
        raise ValueError('Cannot read the configured empty reference image')
    return config, image


class ShelfInventory:
    """One camera, one known shelf, with fresh consecutive-frame evidence."""

    def __init__(self, config, reference, reference_markers=None):
        import numpy as np

        required = {'camera_id', 'shelf_id', 'frame_size', 'empty_reference', 'slots'}
        optional = {'stable_frames', 'anchor_tolerance_px', 'min_marker_px',
                    'empty_pixel_delta', 'empty_mean_delta', 'empty_changed_fraction'}
        if not isinstance(config, dict) or not required <= config.keys() or config.keys() - required - optional:
            raise ValueError('Invalid camera configuration fields')
        self.camera_id = config['camera_id']
        self.shelf_id = config['shelf_id']
        if not isinstance(self.camera_id, str) or _CAMERA_ID.fullmatch(self.camera_id) is None:
            raise ValueError('Invalid camera_id')
        if not isinstance(self.shelf_id, str) or self.shelf_id not in SHELVES:
            raise ValueError('Unknown shelf_id')
        size = config['frame_size']
        if not isinstance(size, list) or len(size) != 2:
            raise ValueError('frame_size must be [width,height]')
        self.width = _integer(size[0], 64, 4096, 'width')
        self.height = _integer(size[1], 64, 4096, 'height')
        self.stable_frames = _integer(config.get('stable_frames', 3), 2, 10, 'stable_frames')
        self.anchor_tolerance = _number(config.get('anchor_tolerance_px', 8), 1, 30, 'anchor_tolerance_px')
        self.min_marker_px = _number(config.get('min_marker_px', 40), 16, 256, 'min_marker_px')
        self.pixel_delta = _number(config.get('empty_pixel_delta', 25), 5, 50, 'empty_pixel_delta')
        self.mean_delta = _number(config.get('empty_mean_delta', 8), 1, 20, 'empty_mean_delta')
        self.changed_fraction = _number(config.get('empty_changed_fraction', .025), 0, .10, 'empty_changed_fraction')

        self.rois = {}
        slots = config['slots']
        if not isinstance(slots, list) or len(slots) != 4:
            raise ValueError('Exactly four calibrated slot ROIs are required')
        for slot in slots:
            if not isinstance(slot, dict) or set(slot) != {'slot_id', 'roi'}:
                raise ValueError('Invalid slot ROI fields')
            slot_id, roi = slot['slot_id'], slot['roi']
            if type(slot_id) is not int or slot_id not in SHELVES[self.shelf_id] or slot_id in self.rois:
                raise ValueError('Slot ID must belong to the configured shelf and be unique')
            if not isinstance(roi, list) or len(roi) != 4 or any(type(v) is not int for v in roi):
                raise ValueError('ROI must be [x0,y0,x1,y1] in reference pixels')
            x0, y0, x1, y1 = roi
            if not (0 <= x0 < x1 <= self.width and 0 <= y0 < y1 <= self.height
                    and x1 - x0 >= self.min_marker_px and y1 - y0 >= self.min_marker_px):
                raise ValueError('Slot ROI is outside the calibrated frame or too small')
            if any(_overlaps(roi, other) for other in self.rois.values()):
                raise ValueError('Calibrated slot ROIs must not overlap')
            self.rois[slot_id] = tuple(roi)

        if not self._frame_ok(reference):
            raise ValueError('Empty reference must match the calibrated BGR frame size')
        if reference_markers is None:
            from agv.perception.aruco import detect
            reference_markers = detect(reference)
        self.anchors = {}
        self.reference = {}
        self.textured = {}
        for slot_id, roi in self.rois.items():
            hits = [m for m in reference_markers if m.id == slot_id]
            if len(hits) != 1 or _shortest_side(hits[0]) < self.min_marker_px:
                raise ValueError('Reference must show each slot marker once at sufficient size')
            self.anchors[slot_id] = np.asarray(hits[0].corners, dtype=float).reshape(4, 2).copy()
            if any(_overlaps(roi, _marker_bounds(m)) for m in reference_markers):
                raise ValueError('Empty reference slot ROI must exclude shelf and product markers')
            region = _crop(reference, roi).copy()
            self.reference[slot_id] = region
            # A nearly uniform region can match an unmarked plain box. Require
            # spatial variation, not just three differing colour channels.
            self.textured[slot_id] = all(float(p.std()) >= 10
                                         for p in _quadrants(region.astype(float).mean(axis=2)))
        self.reset()

    @classmethod
    def load(cls, path):
        config, image = _read_calibration(path)
        return cls(config, image)

    def reset(self):
        self._previous = {}
        self._runs = {}
        self._last_capture = None

    def _frame_ok(self, image):
        import numpy as np
        return (isinstance(image, np.ndarray) and image.dtype == np.uint8
                and image.shape == (self.height, self.width, 3))

    def _anchor_visible(self, slot_id, markers):
        import numpy as np
        hits = [m for m in markers if m.id == slot_id]
        if len(hits) != 1 or _shortest_side(hits[0]) < self.min_marker_px:
            return False
        drift = np.linalg.norm(np.asarray(hits[0].corners) - self.anchors[slot_id], axis=1)
        return bool(np.isfinite(drift).all() and drift.max() <= self.anchor_tolerance)

    def _empty_visible(self, slot_id, image):
        import numpy as np
        if not self.textured[slot_id]:
            return False
        delta = np.abs(_crop(image, self.rois[slot_id]).astype(np.int16)
                       - self.reference[slot_id].astype(np.int16)).max(axis=2)
        return (bool(delta.mean() <= self.mean_delta)
                and all(float((p > self.pixel_delta).mean()) <= self.changed_fraction
                        for p in _quadrants(delta)))

    def telemetry_markers(self, markers):
        """Exclude other shelves' products from legacy telemetry on a shared frame."""
        for marker in markers:
            if marker.id in self.rois:
                yield marker
            elif marker.id in PRODUCTS:
                bounds = _marker_bounds(marker)
                if any(_inside(bounds, roi) for roi in self.rois.values()):
                    yield marker

    def classify(self, image, markers):
        """Classify each calibrated ROI using the detector's full marker corners."""
        result = {slot_id: UNKNOWN for slot_id in self.rois}
        if not self._frame_ok(image):
            return result
        bounded_markers = [(m, _marker_bounds(m)) for m in markers]
        # A slot marker only proves the calibration is still visible. Occupancy
        # must come from a single unambiguous product, or a known-empty image.
        for slot_id, roi in self.rois.items():
            if not self._anchor_visible(slot_id, markers):
                continue
            hits = [(m, bounds) for m, bounds in bounded_markers if _overlaps(roi, bounds)]
            if len(hits) == 1:
                marker, bounds = hits[0]
                if marker.id in PRODUCTS and _shortest_side(marker) >= self.min_marker_px and _inside(bounds, roi):
                    result[slot_id] = ('occupied', marker.id)
            elif not hits and self._empty_visible(slot_id, image):
                result[slot_id] = EMPTY
        return result

    def _payload(self, captured_at, states):
        _capture_time(captured_at)
        slots = []
        for slot_id in SHELVES[self.shelf_id]:
            state, marker_id = states[slot_id]
            slots.append(dict(slot_id=slot_id, state=state, marker_id=marker_id,
                              product_type=PRODUCTS.get(marker_id)))
        return dict(camera_id=self.camera_id, capture_id=uuid.uuid4().hex,
                    captured_at=captured_at, shelf_id=self.shelf_id, slots=slots)

    def unknown(self, captured_at):
        self.reset()
        return self._payload(captured_at, {slot_id: UNKNOWN for slot_id in self.rois})

    def observe(self, image, markers, captured_at):
        # A repeated, reversed or delayed capture cannot contribute evidence.
        _capture_time(captured_at)
        last = self._last_capture
        if last is not None and captured_at <= last:
            return self.unknown(captured_at)
        if last is not None and captured_at - last > 2.5:
            self.reset()
        self._last_capture = captured_at
        states = self.classify(image, markers)
        stable = {}
        for slot_id, value in states.items():
            count = self._runs.get(slot_id, 0) + 1 if value == self._previous.get(slot_id) else 1
            self._runs[slot_id] = min(count, self.stable_frames)
            self._previous[slot_id] = value
            stable[slot_id] = value if count >= self.stable_frames else UNKNOWN
        return self._payload(captured_at, stable)


def load_camera_shelves(paths):
    """Check that all four-slot calibrations can share one physical image."""
    shelves = {}
    for path in paths:
        shelf = ShelfInventory.load(path)
        if shelf.shelf_id in shelves:
            raise ValueError('Duplicate shelf_id on one camera')
        for other in shelves.values():
            if shelf.camera_id != other.camera_id or (shelf.width, shelf.height) != (other.width, other.height):
                raise ValueError('Shared camera configurations require matching camera_id and frame_size')
            if any(_overlaps(a, b) for a in shelf.rois.values() for b in other.rois.values()):
                raise ValueError('Slot ROIs on different shelves must not overlap')
        shelves[shelf.shelf_id] = shelf
    return shelves


def inspect_reference(path):
    """Report actual image size and marker corners from a calibration photo."""
    from agv.perception.aruco import detect

    image = _read_color_image(path)
    if image is None:
        raise ValueError('Cannot read the reference photo')
    return {'frame_size': [image.shape[1], image.shape[0]],
            'markers': [{'id': marker.id,
                         'corners': marker.corners.round(1).tolist(),
                         'shortest_side_px': round(_shortest_side(marker), 1)}
                        for marker in detect(image)]}


def check_config(path, preview_out=None):
    """Check calibration, optionally drawing the assigned ROIs on the photo."""
    import cv2
    import numpy as np

    config, image = _read_calibration(path)
    inventory = ShelfInventory(config, image)
    if preview_out is not None:
        if preview_out.exists():
            raise ValueError('Calibration preview already exists')
        for slot_id, (x0, y0, x1, y1) in inventory.rois.items():
            anchor = inventory.anchors[slot_id].round().astype(np.int32)
            point = tuple(anchor.mean(axis=0).round().astype(int))
            colour = (0, 160, 0) if inventory.textured[slot_id] else (0, 0, 200)
            cv2.rectangle(image, (x0, y0), (x1 - 1, y1 - 1), colour, 2)
            cv2.polylines(image, [anchor.reshape(-1, 1, 2)], True, colour, 2)
            cv2.line(image, point, ((x0 + x1) // 2, y1 - 1), colour, 2)
            cv2.putText(image, str(slot_id), (x0 + 4, y0 + 24),
                        cv2.FONT_HERSHEY_SIMPLEX, .8, colour, 2)
        if not save_calibration_image(preview_out, image):
            raise RuntimeError('Cannot save calibration preview')
    return {'camera_id': inventory.camera_id, 'shelf_id': inventory.shelf_id,
            'frame_size': [inventory.width, inventory.height],
            'slots': [{'slot_id': slot_id, 'roi': list(inventory.rois[slot_id]),
                       'empty_reference_ready': inventory.textured[slot_id]}
                      for slot_id in SHELVES[inventory.shelf_id]]}


def main():
    parser = argparse.ArgumentParser(description='Inspect an empty reference photo or validate shelf calibration offline')
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--inspect', type=Path, help='show marker corners and frame size in a reference image')
    action.add_argument('--check-config', type=Path, help='validate the selected shelf and all four ROIs')
    parser.add_argument('--preview-out', type=Path, help='save labeled ROI/marker calibration preview with --check-config')
    args = parser.parse_args()
    if args.preview_out is not None and args.check_config is None:
        parser.error('--preview-out requires --check-config')
    report = (inspect_reference(args.inspect) if args.inspect is not None
              else check_config(args.check_config, args.preview_out))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
