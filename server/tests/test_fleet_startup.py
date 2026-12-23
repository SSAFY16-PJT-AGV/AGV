"""Exercise the attended Pi session configuration without opening any connection."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from field02.transfer_session import fleet_profile, select_vehicles
from server.field_projection import attended_view
from server.live_runtime import load_live_runtime
from server.tests.test_live_runtime import Transport


class FleetStartupTests(TestCase):
    def setUp(self):
        for name in ('socket.socket', 'subprocess.Popen', 'webbrowser.open'):
            self.enterContext(patch(name, side_effect=AssertionError('offline only')))
        self.settings = dict(PI_SSH_TARGET='pi@tower.local', PI_MQTT_PORT='1883',
                             JETSON_01_SSH_TARGET='bot@first.local', JETSON_02_SSH_TARGET='bot@second.local',
                             AGV_JETSON_01='physical-1', AGV_JETSON_02='physical-2')
        self.enterContext(patch('builtins.print'))

    def test_two_bound_ids_and_one_pose_source_for_web_and_twin(self):
        with patch('builtins.input', side_effect=['N02 N07', 'N08 N06']):
            cfg = select_vehicles(self.settings)
        folder = Path(self.enterContext(TemporaryDirectory()))
        config = folder / 'live.json'
        config.write_text(json.dumps(cfg),encoding='utf8')
        with patch.dict(os.environ, {'AGV_LIVE_CONFIG': str(config)},clear=True), \
                patch('server.live_runtime.LiveMqtt.from_env',Transport):
            rt = load_live_runtime()
        self.addCleanup(rt.stop)
        rt.mqtt.snapshot = lambda: dict(ready=True, connected=True)
        self.assertTrue(rt.manual_transfer)
        self.assertFalse(rt.auto_observe)
        self.assertEqual(rt.twin.mapping, {'physical-1':'AGV_01','physical-2':'AGV_02'})
        for robot, spec in rt.robots.items():
            rt.on_message('conn',robot,'online',1)
            node = spec['start_node']
            x,y = rt.geometry.nodes[node]
            rt.on_message('state',robot,dict(ts=rt.clock(),robot_session=robot+'-test',map_id=rt.map_ref,
                pose=dict(x=x,y=y,th=round(rt.geometry.heading_at_end(spec['incoming_edge']),1),src='start'),
                last_node=node,status='IDLE',order_id=None,seq=None,released_until=None,error=None,
                rejected=None,task=None,carrying=None,edge=None,next_node=None,hold_ready=True),1)
        rt.tick()
        self.assertFalse(rt.mqtt.orders)
        result = attended_view(rt,rt.snapshot(),{'tracking':{'state':'stopped'}})
        vehicles = result['vision']['tracking']['robots']
        self.assertEqual([r['current_node'] for r in vehicles], ['N07','N06'])
        twin = {r['data']['agv_id']:r['data'] for r in rt.twin.events_since()[1] if r['type']=='robot.state'}
        for vehicle in vehicles:
            for key in ('current_node','x','y','yaw'):
                self.assertEqual(vehicle[key],twin[vehicle['agv_id']][key])

    def test_unregistered_and_skipped_robot_have_no_authority(self):
        with patch('builtins.input', side_effect=['','N08 N06']):
            self.assertEqual(list(select_vehicles(self.settings)['robots']), ['physical-2'])
        self.settings.pop('JETSON_02_SSH_TARGET')
        with patch('builtins.input', side_effect=['N02 N07']):
            self.assertEqual(list(select_vehicles(self.settings)['robots']), ['physical-1'])

    def test_unknown_duplicate_and_incompatible_positions_rejected(self):
        for poses in ({}, {'01':('N02','N07'),'02':('N01','N07')},
                      {'01':('N05','N06')},{'03':('N08','N06')}):
            with self.assertRaises(ValueError):
                fleet_profile(poses)
        self.settings['JETSON_01_SSH_TARGET'] = self.settings['JETSON_02_SSH_TARGET']
        with self.assertRaises(ValueError):
            select_vehicles(self.settings)
