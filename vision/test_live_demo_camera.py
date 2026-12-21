import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from vision.live_demo_camera import CAMERAS, SCENARIOS, ShelfCameraFixture, _demo_port, _pickup_order


try:
    import cv2
    import numpy
except ImportError:
    cv2 = numpy = None


@unittest.skipIf(cv2 is None, 'requires NumPy and OpenCV')
class LiveDemoCameraTests(unittest.TestCase):
    def test_actual_marker_detector_produces_stock_for_the_real_shipment_planner(self):
        from server.live_inventory import LiveInventory

        fixtures = {shelf: ShelfCameraFixture(shelf) for shelf in CAMERAS}
        with TemporaryDirectory() as directory:
            now = [100.0]
            store = LiveInventory(Path(directory) / 'slots.sqlite',
                                  {camera: shelf for shelf, camera in CAMERAS.items()}, clock=lambda: now[0])
            for index in range(3):
                for shelf, fixture in fixtures.items():
                    stock, diagnostic = fixture.capture_bundle(now[0])
                    if shelf == 'N02':
                        topic, telemetry = diagnostic
                        self.assertEqual(topic, 'vision/markers/N02')
                        self.assertEqual(telemetry['captured_at'], stock['captured_at'])
                        self.assertTrue(telemetry['online'])
                        self.assertEqual(sorted(row['id'] for row in telemetry['markers']), [5, 6, 7, 8, 30])
                        self.assertTrue(all(row['px'] > 40 for row in telemetry['markers']))
                    else:
                        self.assertIsNone(diagnostic)
                    store.ingest('vision/shelf/' + shelf, stock)
                    if index < 2:
                        self.assertTrue(all(row['state'] == 'unknown' for row in stock['slots']))
                now[0] += 1
            job = store.plan_shipment('milk')
            self.assertEqual((job['source_slot_id'], job['destination_slot_id']), (5, 21))
            self.assertIsNone(store.plan_shipment('milk'))

    def test_fixture_renders_dedicated_markers_for_the_customer_shelf(self):
        from agv.perception.aruco import detect

        fixture = ShelfCameraFixture('N06')
        self.assertEqual(sorted(marker.id for marker in detect(fixture.image)), [21, 22, 23, 24])
        for i in range(3):
            stock = fixture.capture(50 + i)
        self.assertTrue(all(row['state'] == 'empty' for row in stock['slots']))

    def test_warehouse_sort_uses_real_marker_based_tissue_replenishment(self):
        from server.live_inventory import LiveInventory

        scenario = 'warehouse-sort'
        cameras = SCENARIOS[scenario]['cameras']
        fixtures = {shelf: ShelfCameraFixture(shelf, scenario=scenario) for shelf in cameras}
        with TemporaryDirectory() as directory:
            now = [200.0]
            store = LiveInventory(Path(directory) / 'slots.sqlite',
                                  {camera: shelf for shelf, camera in cameras.items()}, clock=lambda: now[0])
            for _ in range(3):
                for shelf, fixture in fixtures.items():
                    stock, diagnostic = fixture.capture_bundle(now[0])
                    self.assertIsNone(diagnostic)
                    store.ingest('vision/shelf/' + shelf, stock)
                now[0] += 1
            job = store.plan_replenishment()
            self.assertEqual((job['product_type'], job['source_slot_id'], job['destination_slot_id']),
                             ('tissue', 2, 9))
            self.assertIsNone(store.plan_replenishment())

    def test_warehouse_milk_uses_real_n02_markers_and_milk_replenishment(self):
        from server.live_inventory import LiveInventory

        scenario = 'warehouse-milk'
        cameras = SCENARIOS[scenario]['cameras']
        fixtures = {shelf: ShelfCameraFixture(shelf, scenario=scenario) for shelf in cameras}
        with TemporaryDirectory() as directory:
            now = [300.0]
            store = LiveInventory(Path(directory) / 'slots.sqlite',
                                  {camera: shelf for shelf, camera in cameras.items()}, clock=lambda: now[0])
            for _ in range(3):
                for shelf, fixture in fixtures.items():
                    stock, diagnostic = fixture.capture_bundle(now[0])
                    if shelf == 'N02':
                        topic, telemetry = diagnostic
                        self.assertEqual(topic, 'vision/markers/N02')
                        self.assertEqual(telemetry['captured_at'], stock['captured_at'])
                        self.assertEqual(sorted(row['id'] for row in telemetry['markers']), [5, 6, 7, 8])
                    else:
                        self.assertIsNone(diagnostic)
                    store.ingest('vision/shelf/' + shelf, stock)
                now[0] += 1
            job = store.plan_replenishment()
            self.assertEqual((job['product_type'], job['source_slot_id'], job['destination_slot_id']),
                             ('milk', 1, 5))
            self.assertIsNone(store.plan_replenishment())


class LiveDemoFixtureEnvelopeTests(unittest.TestCase):
    def test_normal_and_pi_forwarded_broker_ports_are_rejected(self):
        for port in (1883, 8883, 11883, 11885):
            with self.assertRaises(ValueError):
                _demo_port(port)
        self.assertEqual(_demo_port(51883), 51883)

    def test_only_live_matching_milk_pickup_order_halts_the_fixture(self):
        topic = 'agv/physical-demo/order'
        order = {'order_id': 'picked', 'map_id': 'mat_ssafy_v3@v0', 'seq': 1,
                 'action_at_end': {'type': 'pick', 'slot_id': 5, 'product_type': 'milk'}}
        message = SimpleNamespace(topic=topic, retain=False, qos=1, payload=json.dumps(order).encode())
        self.assertEqual(_pickup_order(message, {topic}), 'picked')
        message.retain = True
        self.assertIsNone(_pickup_order(message, {topic}))
        message.retain = False
        self.assertIsNone(_pickup_order(message, {'agv/physical-other/order'}))
        order['action_at_end']['slot_id'] = 6
        message.payload = json.dumps(order).encode()
        self.assertIsNone(_pickup_order(message, {topic}))
        order['action_at_end'] = {'type': 'pick', 'slot_id': 2, 'product_type': 'tissue'}
        message.payload = json.dumps(order).encode()
        self.assertEqual(_pickup_order(message, {topic}, 'warehouse-sort'), 'picked')
        order['action_at_end'] = {'type': 'pick', 'slot_id': 1, 'product_type': 'milk'}
        message.payload = json.dumps(order).encode()
        self.assertEqual(_pickup_order(message, {topic}, 'warehouse-milk'), 'picked')


if __name__ == '__main__':
    unittest.main()
