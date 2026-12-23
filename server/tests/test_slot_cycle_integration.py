"""Trace real field orders through the vehicle and SC adapter without a broker or motors."""
import json
from pathlib import Path
from types import SimpleNamespace
import time

from agv.link import LinkController
from agv.nav import NavMap
from agv.slot_map import SlotMap
from agv.spur_start import SpurNavigator
from agv.tests.test_prepare_pick import Link, MAP, Runner
from agv.tests.test_slot_pose import PoseCase
from server.field_station import FieldStation


class ReceiverRunner(Runner):
    def __init__(self, nav):
        super().__init__()
        self.nav = nav
        self._sent = (0., 0.)

    def resume(self):
        self.nav.resumed()
        return super().resume()


class SlotRoundTrip(PoseCase):
    def setUp(self):
        super().setUp()
        self.map = NavMap.load(MAP)
        self.layout = SlotMap(self.map)

    def connect_arc_shelves(self, ready):
        self.driver = self.connected(map_id=self.layout.map_ref, ready=ready,
                                     layout={s: self.layout.binding(s) for s in ready},
                                     pan_increases_toward='right')

    def start_session(self, folder):
        self.nav = SpurNavigator(self.map, start='D07', hold_at_end=True)
        self.link = Link()
        self.runner = ReceiverRunner(self.nav)
        self.ctl = LinkController(self.link, self.nav, self.map.raw, start_node='D07',
                                  slot_driver=self.driver)
        self.ctl.attach(self.runner)
        service = self.service = FieldStation(folder, '0123456789abcdef', choose=True)
        service.link = True

        def publish(topic, payload, **kwargs):
            self.assertEqual(service.base + 'order', topic)
            self.link.send(json.loads(payload))
            return SimpleNamespace(rc=0)

        service.client = SimpleNamespace(publish=publish)
        now = time.monotonic()
        service.watchers[1] = now
        service.receive('conn', 'online', now)
        self.report(self.ctl.step())

    def report(self, state):
        now = time.monotonic()
        self.service.watchers[1] = now
        self.service.receive('state', state, now)
        self.service.tick(now)

    def cycle(self, command, shelf, slot, goals):
        service = self.service
        order = service.submit(command)
        end = self.layout.destination(shelf, slot)
        self.assertEqual(order['nodes'][-2:], [shelf, end])
        before = len(self.bus.writes)
        leaving = self.ctl.step()
        self.assertEqual(leaving['status'], 'MOVING', leaving)
        self.assertIsNone(leaving['task'])
        self.assertIsNone(leaving['rejected'])
        self.assertEqual(before, len(self.bus.writes))
        self.report(leaving)
        # Inject the parking observation only. The order, stop event, feedback,
        # reverse path, and acceptance of the next order are real application code.
        self.nav.departure = None
        self.nav.spur = dict(node=end, state='entering', parent=shelf)
        result = self.nav.spur_arrived()
        self.runner.state = 'park'
        self.runner._end_lost = False
        self.runner._park = dict(target=100., res=result)
        self.ctl.step()
        self.runner._park = None
        self.runner._parked = dict(j=40., side='left')
        self.runner.odo = 100.
        self.runner.hold('nav_hold')
        working = self.ctl.step()
        self.assertEqual('WORKING', working['status'], working)
        service.receive('event', self.link.events[-1], time.monotonic())
        self.report(working)
        self.assertNotEqual('PARKED', service.m.phase)
        for _ in range(200):
            time.sleep(.005)
            result = self.ctl.step()
            if result['status'] != 'WORKING':
                break
        self.assertEqual('IDLE', result['status'], result)
        self.assertEqual(result['task'], dict(action='prepare_pick', shelf=shelf,
                                              slot=slot, phase='drive_ready'))
        self.assertIsNone(result['carrying'])
        self.assertEqual(goals, self.bus.writes[before:])
        self.report(result)
        self.assertEqual('PARKED', service.m.phase, service.m.reason)
        return order

    def test_patch_checked_station_order_is_accepted_by_vehicle(self):
        self.connect_arc_shelves({
            'N02': {'3': {'1': 518, '2': 409, '3': 501, '5': 530}}})
        self.start_session(self.path.parent)
        order = self.service.submit('이동 N04')
        state = self.ctl.step()
        self.assertEqual(order['nodes'], ['D07', 'N07', 'N01', 'J02', 'J03', 'N04'])
        self.assertEqual(self.nav.route, order['nodes'])
        self.assertEqual(self.nav.target, order['released_until'])
        self.assertEqual(state['status'], 'MOVING')
        self.assertIsNone(state['rejected'])
        self.assertEqual(self.runner.resume_count, 1)
        self.assertFalse(self.bus.writes)

    def test_pose_drift_between_orders_blocks_even_an_empty_departure(self):
        self.connect_arc_shelves({
            'N02': {'3': {'1': 518, '2': 409, '3': 501, '5': 530}}})
        self.start_session(self.path.parent)
        first = self.cycle('준비 N02 3', 'N02', 3, [(2, 409), (1, 518), (1, 510), (2, 400)])
        self.bus.regs[5][56] += 20
        self.service.submit('이동 N03 ' + first['order_id'])
        state = self.ctl.step()
        self.assertEqual('ERROR', state['status'])
        self.assertEqual(first['order_id'], state['order_id'])
        self.assertEqual(1, self.runner.resume_count)
        self.assertEqual(4, len(self.bus.writes))

    def test_two_shelves_then_empty_trip_in_one_receiver_session(self):
        self.connect_arc_shelves({
            'N02': {'3': {'1': 518, '2': 409, '3': 501, '5': 530}},
            'N01': {'1': {'1': 504, '2': 402, '3': 501, '5': 530}}})
        self.start_session(self.path.parent)
        first = self.cycle('준비 N02 3', 'N02', 3, [(2, 409), (1, 518), (1, 510), (2, 400)])
        second = self.cycle('준비 N01 1 ' + first['order_id'], 'N01', 1,
                            [(2, 402), (1, 504), (1, 510), (2, 400)])
        self.link.send(first)
        self.assertEqual(second['order_id'], self.ctl.step()['order_id'])
        self.service.submit('이동 N03 ' + second['order_id'])
        state = self.ctl.step()
        self.assertEqual('MOVING', state['status'], state)
        self.assertIsNone(state['task'])
        self.assertEqual(3, self.runner.resume_count)
        self.assertEqual(2, len(self.link.events))
        self.assertEqual(8, len(self.bus.writes))
        self.sdk.PortHandler.assert_called_once()

    def test_configured_slots_use_the_requested_target_and_reverse_the_path(self):
        config = Path(MAP).resolve().parents[1] / 'agv/config/perception.json'
        layout = json.loads(config.read_text(encoding='utf8'))['shelf']['shelf_ids']
        # Each pan is within a ten-tick step of home, with disjoint feedback bands.
        pans = [502, 507, 513, 518]
        ready = {shelf: {str(i): {'1': pans[i - 1], '2': 400 + row, '3': 501, '5': 530}
                         for i, _ in enumerate(numbers, 1)}
                 for row, (shelf, numbers) in enumerate(sorted(layout.items()), 1)}
        self.connect_arc_shelves(ready)
        for row, (shelf, numbers) in enumerate(sorted(layout.items()), 1):
            for slot, number in enumerate(numbers, 1):
                with self.subTest(shelf=shelf, slot=slot):
                    folder = self.path.parent / str(number)
                    folder.mkdir()
                    self.start_session(folder)
                    self.cycle('준비 %s %d' % (shelf, slot), shelf, slot,
                               [(2, 400 + row), (1, pans[slot - 1]), (1, 510), (2, 400)])
