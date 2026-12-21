"""The Pi observer must never inherit dispatch or simulation settings."""
import os
import unittest
from unittest.mock import patch

from server.tools import pi_control


class PiControlTests(unittest.TestCase):
    def test_camera_relay_forwards_only_loopback_and_rejects_other_services(self):
        from server.tools.n02_relay import command
        settings = dict(PI_SSH_TARGET='pi@unit.test', PI_MQTT_PORT='1883')
        self.assertEqual(command(settings, '8080')[-5:],
                         ['-L', '127.0.0.1:11885:127.0.0.1:1883',
                          '-L', '127.0.0.1:11884:127.0.0.1:8080', 'pi@unit.test'])
        for port in ('22', '1883', '0', '65536', '8000 -R', '127.0.0.1:8000'):
            with self.assertRaises(ValueError):
                command(settings, port)

    def test_forwarding_is_loopback_only(self):
        args = pi_control.ssh_args(dict(PI_SSH_TARGET='pi@unit.test', PI_MQTT_PORT='1883'))
        self.assertEqual(args[-2:], ['127.0.0.1:11883:127.0.0.1:1883', 'pi@unit.test'])
        self.assertIn('-NT', args)
        self.assertIn('ExitOnForwardFailure=yes', args)
        self.assertIn('StrictHostKeyChecking=ask', args)

    def test_reject_options_and_invalid_ports(self):
        for target, port in [('-oOption@host', '1883'), ('pi@host -R', '1883'),
                             ('pi@host', '0'), ('pi@host', '65536')]:
            with self.assertRaises(ValueError):
                pi_control.ssh_args(dict(PI_SSH_TARGET=target, PI_MQTT_PORT=port))

    def test_sandbox_stays_separate_and_observation_auth_is_preserved(self):
        with patch.dict(os.environ, dict(MQTT_HOST='example.invalid', MQTT_PASSWORD='unused',
                                         AGV_SIM_CONFIG='unused', AGV_TWIN_WEBSOCKET='1',
                                         AGV_OBSERVATION_API_TOKEN='a' * 32), clear=True):
            env = pi_control.observation_env()
        self.assertEqual((env['MQTT_HOST'], env['MQTT_PORT']), ('127.0.0.1', '11883'))
        self.assertEqual(env['AGV_OBSERVATION_API_TOKEN'], 'a' * 32)
        self.assertEqual(env['PYTHON_DOTENV_DISABLED'], '1')
        for name in ('AGV_SIM_CONFIG', 'AGV_TWIN_WEBSOCKET', 'MQTT_PASSWORD'):
            self.assertNotIn(name, env)
