"""Field connection preparation with mock DNS/SSH and temporary settings only."""
import ipaddress
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dotenv import dotenv_values

from server.tools import session_ssh as ssh


JETSON, PI = ssh.DEVICE_NAMES
DEVICES = {JETSON: 'jetbot@192.168.20.2', PI: 'pi@192.168.20.3', 'PI_MQTT_PORT': '1883'}
PUBLIC = 'A' * 68
SESSION = {'AGV_SESSION_SSH': 'test-ssh', 'SSH_AUTH_SOCK': 'test-agent'}


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ssh, '_local_addresses', return_value={ipaddress.ip_address('192.168.20.10')}))
        self.enterContext(patch.object(ssh.socket, 'gethostname', return_value='controller-pc'))
        self.enterContext(patch.dict(os.environ, {'COMPUTERNAME': 'controller-pc'}))
        self.enterContext(patch.object(ssh.socket, 'getaddrinfo', side_effect=AssertionError('unexpected DNS')))

    def test_numeric_devices_and_sensor_only(self):
        ssh.validate_targets(DEVICES)
        ssh.validate_targets({JETSON: DEVICES[JETSON]}, sensor_only=True)

    def test_local_loopback_same_device_and_invalid_ipv4_are_rejected(self):
        for target in ('jetbot@localhost', 'jetbot@controller-pc', 'jetbot@127.0.0.2',
                       'jetbot@0.0.0.0', 'jetbot@192.168.20.10', 'jetbot@192.168.20.3',
                       'jetbot@192.168.300.1', 'jetbot@foo..bar'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                ssh.validate_targets({**DEVICES, JETSON: target})

    def test_local_hostname_cannot_resolve_to_public_address(self):
        for addresses in ({ipaddress.ip_address('8.8.8.8')},
                          {ipaddress.ip_address('8.8.8.8'), ipaddress.ip_address('192.168.20.3')}):
            with self.subTest(addresses=addresses), patch.object(ssh, '_resolve_addresses',
                    side_effect=[{ipaddress.ip_address('192.168.20.2')}, addresses]):
                with self.assertRaisesRegex(ValueError, '공인 IP'):
                    ssh.validate_targets({**DEVICES, PI: 'pi@raspberrypi.local'})

    def test_host_aliases_cannot_resolve_to_same_or_local_address(self):
        for address, error in [('192.168.20.2', '같은 IP'), ('192.168.20.10', '이 PC')]:
            with self.subTest(address=address), patch.object(ssh, '_resolve_addresses', side_effect=[
                    {ipaddress.ip_address('192.168.20.2')}, {ipaddress.ip_address(address)}]):
                with self.assertRaisesRegex(ValueError, error):
                    ssh.validate_targets({**DEVICES, PI: 'pi@raspberrypi.local'})

    def test_unchanged_offline_device_does_not_block_other_registration(self):
        with patch.object(ssh, '_resolve_addresses', side_effect=[socket.gaierror(),
                {ipaddress.ip_address('192.168.20.3')}]):
            ssh.validate_targets({**DEVICES, JETSON: 'jetbot@offline.local'}, registering={PI})


class AccessTests(unittest.TestCase):
    def test_a_single_batch_check_per_device_uses_the_unlocked_agent(self):
        with patch.object(ssh.subprocess, 'run', return_value=Mock(returncode=0)) as run, patch('builtins.print'):
            ssh.verify_registered_access(DEVICES, SESSION)
        self.assertEqual(run.call_count, 2)
        for call, target in zip(run.call_args_list, (DEVICES[JETSON], DEVICES[PI])):
            args = call.args[0]
            self.assertEqual(args[0], SESSION['AGV_SESSION_SSH'])
            self.assertEqual(args[-2:], [target, 'true'])
            for option in ('BatchMode=yes', 'StrictHostKeyChecking=yes', 'IdentitiesOnly=yes',
                           'ForwardAgent=no', 'PreferredAuthentications=publickey'):
                self.assertIn(option, args)
            self.assertIs(call.kwargs['env'], SESSION)
            self.assertEqual(call.kwargs['timeout'], 15)

    def test_connection_failures_are_classified_without_echoing_ssh_output(self):
        failures = ((b'Connection refused', '연결을 거부'), (b'Operation timed out', '시간이 초과'),
                    (b'Host key verification failed', '호스트 키'), (b'Permission denied', '전용 공개키'),
                    (b'Could not resolve hostname', '호스트 이름'))
        for output, expected in failures:
            with self.subTest(output=output), patch.object(ssh.subprocess, 'run', return_value=Mock(
                    returncode=255, stderr=output + b' SECRET_EXAMPLE_KEY')) as run:
                with self.assertRaisesRegex(RuntimeError, expected) as error:
                    ssh.verify_registered_access(DEVICES, SESSION)
                self.assertNotIn('SECRET_EXAMPLE_KEY', str(error.exception))
                run.assert_called_once()
        with patch.object(ssh.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ssh', 15)):
            with self.assertRaisesRegex(RuntimeError, '시간이 초과'):
                ssh.verify_registered_access({JETSON: DEVICES[JETSON]}, SESSION, sensor_only=True)


class LocalAddressTests(unittest.TestCase):
    def test_windows_ipconfig_also_covers_other_local_adapters(self):
        output = (b'IPv4 address . . . : 192.168.20.10(Preferred)\n'
                  b'IPv4 address . . . : 172.19.0.1\n'
                  b'IPv6 address . . . : fe80::1234%6(Preferred)\n'
                  b'Default Gateway . : 192.168.20.1\n')
        with patch.object(ssh.os, 'name', 'nt'), \
                patch.object(ssh, '_resolve_addresses', return_value={ipaddress.ip_address('192.168.20.10')}), \
                patch.object(ssh.subprocess, 'check_output', return_value=output):
            self.assertEqual(ssh._local_addresses(), {ipaddress.ip_address(address) for address in
                ('192.168.20.10', '172.19.0.1', 'fe80::1234')})


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.settings = root / '.env.pi'
        key = root / 'test-key'
        key.touch()
        key.with_suffix('.pub').write_text('ssh-ed25519 ' + PUBLIC + ' test\n', encoding='ascii')
        self.enterContext(patch.object(ssh, 'SETTINGS', self.settings))
        self.enterContext(patch.object(ssh, 'KEY', key))
        self.enterContext(patch.object(ssh, 'git_bin', return_value=root))
        self.enterContext(patch('builtins.print'))
        self.run = self.enterContext(patch.object(ssh.subprocess, 'run', return_value=Mock(returncode=1)))
        self.validate = self.enterContext(patch.object(ssh, 'validate_targets'))

    def save(self, values):
        self.settings.write_text(''.join(f'{key}={value}\n' for key, value in values.items()), encoding='utf-8')

    def read(self):
        return dict(dotenv_values(self.settings, interpolate=False))

    def setup(self, answers):
        with patch('builtins.input', side_effect=answers):
            ssh.setup()

    def test_unchanged_configuration_reuses_key_without_ssh_or_password(self):
        for registered in (False, True):
            original = dict(DEVICES, AGV_LOOP_FORWARD='1')
            if registered:
                original.update({ssh.REGISTRATION_KEYS[name]: ssh._registration_record(original[name], PUBLIC)
                                 for name in ssh.DEVICE_NAMES})
            self.save(original)
            self.setup(['', '', '', ''])
            self.assertEqual(self.read(), original)
            self.run.assert_not_called()
            self.validate.assert_not_called()

    def test_new_jetson_registers_only_changed_device_and_clears_calibration(self):
        self.save(dict(DEVICES, AGV_LOOP_FORWARD='1'))
        target = 'jetbot@192.168.20.12'
        self.setup([target, '', '', '등록'])
        self.assertEqual(self.run.call_count, 2)  # key encryption check and one SSH registration
        self.assertEqual(self.run.call_args.args[0][-2], target)
        saved = self.read()
        self.assertEqual(saved[JETSON], target)
        self.assertEqual(saved[PI], DEVICES[PI])
        self.assertEqual(saved['AGV_LOOP_FORWARD'], '0')
        self.assertEqual(saved[ssh.REGISTRATION_KEYS[JETSON]], ssh._registration_record(target, PUBLIC))

    def test_explicit_pi_reregistration_requires_permission_and_preserves_jetson_calibration(self):
        original = dict(DEVICES, AGV_LOOP_FORWARD='1')
        self.save(original)
        self.setup(['', '', '', '2', ''])
        self.run.assert_not_called()
        self.assertEqual(self.read(), original)
        self.setup(['', '', '', '2', '등록'])
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args.args[0][-2], DEVICES[PI])
        self.assertEqual(self.read()['AGV_LOOP_FORWARD'], '1')

    def test_invalid_new_device_is_rejected_before_key_operations(self):
        self.save(DEVICES)
        self.validate.side_effect = ValueError('local address')
        with self.assertRaisesRegex(ValueError, 'local address'):
            self.setup(['jetbot@127.0.0.1', '', ''])
        self.run.assert_not_called()
        self.assertEqual(self.read(), DEVICES)

    def test_successful_registration_is_remembered_when_second_device_fails(self):
        self.save(DEVICES)
        new_jetson, new_pi = 'jetbot@192.168.20.12', 'pi@192.168.20.13'
        self.run.side_effect = [Mock(returncode=1), Mock(returncode=0),
                                subprocess.CalledProcessError(255, ['ssh', 'SECRET_EXAMPLE_KEY'])]
        with self.assertRaises(RuntimeError) as error:
            self.setup([new_jetson, new_pi, '', '등록'])
        self.assertNotIn('SECRET_EXAMPLE_KEY', str(error.exception))
        self.assertEqual(self.read()[ssh.REGISTRATION_KEYS[JETSON]], ssh._registration_record(new_jetson, PUBLIC))
        self.assertEqual(self.read()[JETSON], DEVICES[JETSON])
        self.run.reset_mock(side_effect=True)
        self.run.return_value = Mock(returncode=1)
        self.setup([new_jetson, new_pi, '', '등록'])
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args.args[0][-2], new_pi)
        self.assertEqual((self.read()[JETSON], self.read()[PI]), (new_jetson, new_pi))

    def test_first_jetson_is_usable_in_sensor_mode_even_if_pi_fails(self):
        self.run.side_effect = [Mock(returncode=1), Mock(returncode=0),
                                subprocess.CalledProcessError(255, ['ssh'])]
        with self.assertRaises(RuntimeError):
            self.setup([DEVICES[JETSON], DEVICES[PI], '', '등록'])
        self.assertEqual(ssh.load_settings(sensor_only=True)[JETSON], DEVICES[JETSON])
        self.assertNotIn(PI, self.read())
        self.run.reset_mock(side_effect=True)
        self.run.return_value = Mock(returncode=1)
        self.setup(['', DEVICES[PI], '', '등록'])
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args.args[0][-2], DEVICES[PI])

    def test_no_selected_devices_does_not_start_ssh(self):
        self.setup(['-', '-'])
        self.run.assert_not_called()
        self.validate.assert_not_called()
        self.assertFalse(self.settings.exists())


if __name__ == '__main__':
    unittest.main()
