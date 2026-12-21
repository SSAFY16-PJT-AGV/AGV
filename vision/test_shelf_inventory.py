"""Regression tests with generated frames, fake camera and MQTT clients."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None

from vision import n02_publisher
from vision.shelf_inventory import SHELVES, ShelfInventory, check_config, inspect_reference, save_calibration_image


def marker(image, mid, x, y, size=60):
    from agv.perception.aruco import DICT_4X4_50
    cells = np.zeros((6, 6), np.uint8)
    bits = [(DICT_4X4_50[mid] >> bit) & 1 for bit in range(15, -1, -1)]
    cells[1:5, 1:5] = np.reshape(bits, (4, 4)) * 255
    image[y - 10:y + size + 10, x - 10:x + size + 10] = 255
    image[y:y + size, x:x + size] = cv2.resize(
        cells, (size, size), interpolation=cv2.INTER_NEAREST)[:, :, None]


def setup(shelf='N02', textured=True):
    ref = np.full((480, 800, 3), 230, np.uint8)
    slots = []
    for i, slot_id in enumerate(SHELVES[shelf]):
        x = 20 + i * 200
        roi = [x, 30, x + 160, 310]
        slots.append(dict(slot_id=slot_id, roi=roi))
        _, xgrid = np.indices((280, 160))
        pattern = 90 + xgrid if textured else np.full((280, 160), 160)
        ref[30:310, x:x + 160] = pattern[:, :, None]
        marker(ref, slot_id, x + 50, 365)
    config = dict(camera_id='camera-' + shelf, shelf_id=shelf,
                  frame_size=[800, 480], empty_reference='empty.png', slots=slots)
    return config, ref


def slot_states(observation):
    return {s['slot_id']: (s['state'], s['product_type'], s['marker_id']) for s in observation['slots']}


@unittest.skipIf(np is None, 'requires NumPy and OpenCV')
class ShelfInventoryTests(unittest.TestCase):
    def setUp(self):
        from agv.perception.aruco import detect
        self.detect = detect
        self.config, self.reference = setup()
        self.inventory = ShelfInventory(self.config, self.reference)

    def observe(self, frame, at):
        return self.inventory.observe(frame, self.detect(frame), at)

    def settle(self, frame, first=100):
        result = None
        markers = self.detect(frame)
        for second in range(3):
            result = self.inventory.observe(frame, markers, first + second)
        return result

    def test_real_detector_and_geometry_distinguish_empty_and_unmarked_object(self):
        frame = self.reference.copy()
        marker(frame, 30, 70, 100)
        frame[90:250, 240:340] = 230               # unmarked object in slot 6
        frame[355:435, 460:560] = 230             # slot marker 7 obscured
        first = self.observe(frame, 100)
        self.assertTrue(all(s['state'] == 'unknown' for s in first['slots']))
        self.observe(frame, 101)
        last = self.observe(frame, 102)
        self.assertEqual(slot_states(last), {
            5: ('occupied', 'milk', 30), 6: ('unknown', None, None),
            7: ('unknown', None, None), 8: ('empty', None, None)})
        self.assertEqual(set(last), {'camera_id', 'shelf_id', 'capture_id', 'captured_at', 'slots'})
        self.assertNotEqual(first['capture_id'], last['capture_id'])
        self.assertEqual(last['captured_at'], 102)
        self.assertEqual(last['camera_id'], 'camera-N02')

    def test_duplicates_in_one_slot_are_unknown_but_same_product_in_different_slots_is_allowed(self):
        frame = self.reference.copy()
        marker(frame, 31, 65, 70)
        marker(frame, 31, 65, 200)
        marker(frame, 30, 270, 100)
        marker(frame, 30, 470, 100)
        marker(frame, 49, 670, 100)               # unknown product marker
        result = self.settle(frame)
        self.assertEqual(slot_states(result), {
            5: ('unknown', None, None), 6: ('occupied', 'milk', 30),
            7: ('occupied', 'milk', 30), 8: ('unknown', None, None)})

    def test_drift_wrong_size_and_changes_invalidate_known_results_immediately(self):
        known = self.settle(self.reference)
        self.assertTrue(all(s['state'] == 'empty' for s in known['slots']))
        changed = self.reference.copy()
        marker(changed, 32, 70, 100)
        changed[355:435, 260:350] = 230
        marker(changed, 6, 285, 365)              # anchor drift is 15 px
        result = self.observe(changed, 103)
        self.assertEqual(slot_states(result)[5], ('unknown', None, None))
        self.assertEqual(slot_states(result)[6], ('unknown', None, None))
        self.assertEqual(slot_states(self.observe(changed, 104))[5], ('unknown', None, None))
        self.assertEqual(slot_states(self.observe(changed, 105))[5], ('occupied', 'egg', 32))
        bad_size = self.inventory.observe(changed[:, :700], [], 106)
        self.assertTrue(all(s['state'] == 'unknown' for s in bad_size['slots']))

    def test_stale_or_repeated_capture_cannot_finish_stability_window(self):
        self.observe(self.reference, 100)
        self.observe(self.reference, 101)
        delayed = self.observe(self.reference, 105)
        self.assertTrue(all(s['state'] == 'unknown' for s in delayed['slots']))
        repeated = self.observe(self.reference, 105)
        self.assertTrue(all(s['state'] == 'unknown' for s in repeated['slots']))
        self.observe(self.reference, 106)
        last = self.observe(self.reference, 107)
        self.assertTrue(all(s['state'] == 'unknown' for s in last['slots']))
        self.assertTrue(all(s['state'] == 'empty' for s in self.observe(self.reference, 108)['slots']))

    def test_plain_background_cannot_confirm_empty(self):
        config, frame = setup(textured=False)
        self.inventory = ShelfInventory(config, frame)
        self.assertTrue(all(s['state'] == 'unknown' for s in self.settle(frame)['slots']))

    def test_other_configured_shelves_and_reference_path(self):
        for shelf in ('N01', 'N06'):
            config, frame = setup(shelf)
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                cv2.imwrite(str(folder / 'empty.png'), frame)
                path = folder / 'camera.json'
                path.write_text(json.dumps(config), encoding='utf-8-sig' if shelf == 'N01' else 'utf-8')
                self.inventory = ShelfInventory.load(path)
                settled = self.settle(frame)
                self.assertEqual(tuple(slot_states(settled)), SHELVES[shelf])
                self.assertTrue(all(s['state'] == 'empty' for s in settled['slots']))

    def test_offline_calibration_inspection_and_labeled_preview(self):
        with tempfile.TemporaryDirectory(prefix='카메라-') as folder:
            folder = Path(folder)
            photo = folder / '빈선반.png'
            self.assertTrue(save_calibration_image(photo, self.reference))
            self.assertFalse(save_calibration_image(photo, self.reference))
            config = folder / '카메라.json'
            config.write_text(json.dumps({**self.config, 'empty_reference': photo.name}), encoding='utf-8-sig')
            report = inspect_reference(photo)
            self.assertEqual(report['frame_size'], [800, 480])
            self.assertEqual(sorted(m['id'] for m in report['markers']), [5, 6, 7, 8])
            self.assertTrue(all(m['shortest_side_px'] > 40 for m in report['markers']))
            preview = folder / '확인.png'
            checked = check_config(config, preview)
            self.assertTrue(all(s['empty_reference_ready'] for s in checked['slots']))
            self.assertTrue(preview.is_file())

    def test_reject_invalid_slot_geometry_and_reference_with_a_product(self):
        self.config['slots'][1]['roi'] = self.config['slots'][0]['roi']
        with self.assertRaisesRegex(ValueError, 'overlap'):
            ShelfInventory(self.config, self.reference)
        config, ref = setup()
        marker(ref, 30, 75, 100)
        with self.assertRaisesRegex(ValueError, 'must exclude'):
            ShelfInventory(config, ref)

    def test_camera_payload_is_accepted_by_real_server_inventory_schema(self):
        from server.live_inventory import LiveInventory
        from server.live_mqtt import _camera
        frame = self.reference.copy()
        marker(frame, 30, 70, 100)
        payload = self.settle(frame)
        _camera(payload, 'N02', 'camera-N02')
        with tempfile.TemporaryDirectory() as folder:
            inventory = LiveInventory(Path(folder) / 'stock.sqlite3', {'camera-N02': 'N02'},
                                      clock=lambda: 102)
            accepted = inventory.ingest('vision/shelf/N02', payload, qos=1, retained=False)
            self.assertEqual(accepted['status'], 'accepted')
            slots = {s['slot_id']: s for s in inventory.snapshot()['slots']}
            self.assertEqual(slots[5]['product_type'], 'milk')
            self.assertEqual(slots[6]['state'], 'empty')
            self.assertEqual(slots[1]['state'], 'unknown')

    def test_capture_uses_one_detection_for_both_legacy_telemetry_and_stock(self):
        from vision.n02_camera import capture
        camera = Mock()
        frame = self.reference.copy()
        marker(frame, 30, 70, 100)
        camera.grab.side_effect = [True, False]
        camera.retrieve.return_value = (True, frame)
        telemetry, stocks = [], []
        with patch('agv.perception.aruco.detect', wraps=self.detect) as detector, \
                patch('vision.n02_camera.time.monotonic', return_value=1):
            with self.assertRaisesRegex(RuntimeError, 'frame unavailable'):
                capture(camera, telemetry.append, clock=lambda: 100,
                        inventory=self.inventory, send_inventory=stocks.append)
            detector.assert_called_once()
        self.assertEqual(sum(m['id'] == 30 for m in json.loads(telemetry[0])['markers']), 1)
        stock = json.loads(stocks[0])
        self.assertEqual(stock['shelf_id'], 'N02')
        self.assertTrue(all(s['state'] == 'unknown' for s in stock['slots']))


class ShelfMqttTests(unittest.TestCase):
    def test_authenticated_sender_uses_qos_one_nonretained_and_no_password_in_argv(self):
        import paho.mqtt.client as mqtt
        client = Mock()
        client.publish.return_value.is_published.return_value = True
        with patch.object(n02_publisher.subprocess, 'run') as run, \
                patch.object(mqtt, 'Client', return_value=client):
            sender = n02_publisher.make_sender(8883, host='broker.example.invalid',
                                               topic='vision/shelf/N02', username='camera',
                                               password='test-secret', tls_ca='test-ca.pem')
            sender(b'{}')
        run.assert_not_called()
        client.username_pw_set.assert_called_once_with('camera', 'test-secret')
        client.tls_set.assert_called_once_with(ca_certs='test-ca.pem')
        client.connect.assert_called_once_with('broker.example.invalid', 8883)
        client.publish.assert_called_once_with('vision/shelf/N02', b'{}', qos=1, retain=False)
        client.disconnect.assert_called_once_with()

    def test_credentials_require_tls_configuration(self):
        with self.assertRaisesRegex(ValueError, 'TLS'):
            n02_publisher.make_sender(1883, username='camera', password='test-secret')


if __name__ == '__main__':
    unittest.main()
