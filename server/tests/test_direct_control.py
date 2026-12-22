import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server.tools import direct_control
from server.tools.live_unreal import editor_environment


class DirectControlTests(unittest.TestCase):
    def test_direct_broker_preserves_only_field_settings_and_uses_live_robot_mapping(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'field.json'
            config.write_text(json.dumps({'robots': {'physical-2': {'twin_id': 'AGV_01'}}}),
                              encoding='utf-8')
            env = direct_control.direct_environment(
                {'MQTT_USERNAME': 'operator', 'AGV_SIM_CONFIG': 'other',
                 'AGV_OBSERVATION_API_TOKEN': 'local-token', 'HTTP_PROXY': 'proxy'},
                {'MQTT_PASSWORD': 'secret', 'MQTT_TLS_CA': 'ca.pem'},
                host='warehouse.example', port=8883, config=config)
        self.assertEqual(env['MQTT_HOST'], 'warehouse.example')
        self.assertEqual(env['MQTT_PORT'], '8883')
        self.assertEqual(env['MQTT_USERNAME'], 'operator')
        self.assertEqual(env['MQTT_PASSWORD'], 'secret')
        self.assertEqual(env['AGV_JETSON_01'], 'physical-2')
        self.assertNotEqual(env['AGV_JETSON_01'], env['AGV_JETSON_02'])
        self.assertEqual(env['AGV_OBSERVATION_API_TOKEN'], 'local-token')
        for key in ('AGV_SIM_CONFIG', 'HTTP_PROXY'):
            self.assertNotIn(key, env)

    def test_launcher_uses_real_server_and_direct_port(self):
        observed = {}
        with patch.object(direct_control, 'dotenv_values', return_value={}), \
                patch.object(direct_control.uvicorn, 'run', side_effect=lambda *a, **kw:
                             observed.update(os.environ)) as execute:
            self.assertEqual(direct_control.main(['--mqtt-host', '192.0.2.12', '--mqtt-port', '1883',
                                                  '--web-port', '8878', '--config',
                                                  str(direct_control.DEFAULT_CONFIG)]), 0)
        execute.assert_called_once_with('server.main:app', host='127.0.0.1', port=8878,
                                        workers=1, proxy_headers=False)
        self.assertEqual(observed['MQTT_HOST'], '192.0.2.12')

    def test_reject_missing_or_url_style_broker_hosts(self):
        for host in (None, '', 'mqtt://example.invalid', 'a b', 'example.invalid/path'):
            with self.assertRaises(ValueError):
                direct_control.direct_environment({}, {}, host=host, port=1883,
                                                  config=direct_control.DEFAULT_CONFIG)

    def test_unreal_receives_only_twin_endpoint_and_observation_tokens(self):
        env = editor_environment({'AGV_MAP_TRACKING': '1', 'AGV_TWIN_URL': 'old', 'MQTT_PASSWORD': 'old'},
                                 {'MQTT_PASSWORD': 'broker-secret', 'AGV_TWIN_UNREAL_TOKEN': 'new-token'}, 8788)
        self.assertEqual(env['AGV_TWIN_URL'], 'ws://127.0.0.1:8788/ws/digital-twin')
        self.assertEqual(env['AGV_TWIN_LIVE_INVENTORY'], '1')
        self.assertEqual(env['AGV_TWIN_UNREAL_TOKEN'], 'new-token')
        self.assertNotIn('AGV_MAP_TRACKING', env)
        self.assertNotIn('MQTT_PASSWORD', env)
