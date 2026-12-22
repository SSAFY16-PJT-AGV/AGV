"""In-memory calibration fixture for camera unit tests. No network publisher."""
import time
from vision.shelf_inventory import SHELVES, ShelfInventory


CAMERAS = {'N02': 'demo-n02', 'N06': 'demo-n06'}
SCENARIOS = {
    'customer-milk': {'cameras': CAMERAS, 'source': 'N02', 'slot': 5, 'marker': 30},
    'warehouse-milk': {'cameras': {'N01': 'demo-n01', 'N02': 'demo-n02'},
                       'source': 'N01', 'slot': 1, 'marker': 30},
    'warehouse-sort': {'cameras': {'N01': 'demo-n01', 'N03': 'demo-n03'},
                       'source': 'N01', 'slot': 2, 'marker': 31},
}
LOOPBACK = '127.0.0.1'


def _draw_marker(image, marker_id, x, y, size=60):
    import cv2
    from agv.perception.scene import marker_cells

    cells = marker_cells(marker_id) * 255
    marker = cv2.resize(cells, (size, size), interpolation=cv2.INTER_NEAREST)
    image[y - 10:y + size + 10, x - 10:x + size + 10] = 255
    image[y:y + size, x:x + size] = marker[:, :, None]


class ShelfCameraFixture:
    """One fixed image fixture calibrated through the real ShelfInventory class."""

    def __init__(self, shelf_id, camera_id=None, *, scenario='customer-milk'):
        import numpy as np

        if scenario not in SCENARIOS or shelf_id not in SCENARIOS[scenario]['cameras']:
            raise ValueError('unknown shelf for this camera fixture scenario')
        spec = SCENARIOS[scenario]
        self.shelf_id = shelf_id
        self.camera_id = spec['cameras'][shelf_id] if camera_id is None else camera_id
        reference = np.full((480, 800, 3), 230, np.uint8)
        _, x_grid = np.indices((280, 160))
        pattern = 90 + x_grid
        regions = []
        for i, slot_id in enumerate(SHELVES[shelf_id]):
            x = 20 + i * 200
            regions.append({'slot_id': slot_id, 'roi': [x, 30, x + 160, 310]})
            # All quadrants of the calibrated, empty shelf have visible texture.
            reference[30:310, x:x + 160] = pattern[:, :, None]
            _draw_marker(reference, slot_id, x + 50, 365)
        self.config = {'camera_id': self.camera_id, 'shelf_id': shelf_id,
                       'frame_size': [800, 480], 'empty_reference': 'synthetic-empty-reference',
                       'slots': regions}
        self.reference = reference
        self.image = reference.copy()
        if shelf_id == spec['source']:
            source_index = SHELVES[shelf_id].index(spec['slot'])
            _draw_marker(self.image, spec['marker'], 70 + source_index * 200, 100)
        self.inventory = ShelfInventory(self.config, self.reference)
        self._last_capture = None

    def capture(self, captured_at=None):
        """Decode actual marker images and emit a fresh calibrated slot capture."""
        return self.capture_bundle(captured_at)[0]

    def capture_bundle(self, captured_at=None):
        """Derive stock and the legacy N02 marker view from one detection."""
        from agv.perception.aruco import detect
        from vision.n02_camera import shortest_side
        from vision.n02_publisher import MARKERS, TOPIC

        captured_at = time.time() if captured_at is None else captured_at
        markers = detect(self.image)
        stock = self.inventory.observe(self.image, markers, captured_at)
        telemetry = None
        if self.shelf_id == 'N02':
            previous = self._last_capture
            elapsed = captured_at - previous if previous is not None else 0
            fps = round(1 / elapsed, 2) if elapsed >= .001 else None
            telemetry = (TOPIC, {'shelf_id': self.shelf_id, 'online': True, 'fps': fps,
                                 'captured_at': captured_at,
                                 'markers': [{'id': marker.id, 'px': shortest_side(marker.corners)}
                                             for marker in markers if marker.id in MARKERS]})
        self._last_capture = captured_at
        return stock, telemetry
