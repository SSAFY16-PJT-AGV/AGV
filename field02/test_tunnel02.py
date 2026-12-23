"""Check the supervised SSH transport without opening sockets or reading credentials."""
import asyncio
import ssl
import unittest
from unittest.mock import AsyncMock, Mock, patch

from field02 import paired_relay


HOST = '192.168.2.123'


class TunnelTests(unittest.TestCase):
    def test_forward_is_loopback_only_and_fails_if_busy(self):
        self.assertEqual(paired_relay.tunnel_args(HOST), [
            '-o', 'ExitOnForwardFailure=yes', '-R', '127.0.0.1:28958:' + HOST + ':28949',
        ])

    def test_rejects_noncanonical_addresses_and_extra_ssh_options(self):
        for host in ('', 'not-an-ip', 'broker.local', '::1', '::ffff:' + HOST,
                     '127.0.0.1', '127.2.3.4', '0.0.0.0', '224.0.0.1', '255.255.255.255',
                     '192.168.002.123', ' ' + HOST, HOST + '/24', HOST + ':1883',
                     '-R 0.0.0.0:28958:' + HOST, HOST + '\n-o ForwardAgent=yes'):
            with self.subTest(host=host), self.assertRaises(ValueError):
                paired_relay.tunnel_args(host)

    def test_tunnel_preserves_server_identity_checks_and_client_certificate(self):
        context = Mock(spec=ssl.SSLContext, check_hostname=True, verify_mode=ssl.CERT_REQUIRED)
        with patch.object(ssl, 'create_default_context', return_value=context) as create:
            self.assertIs(paired_relay.tunnel_context(), context)
        create.assert_called_once_with(cafile='ca.crt')
        context.load_cert_chain.assert_called_once_with('receiver.crt', 'receiver.key')
        self.assertIs(context.check_hostname, True)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)


class TunnelConnectionTests(unittest.TestCase):
    def test_tls_verifies_broker_not_loopback(self):
        context = Mock(spec=ssl.SSLContext)
        streams = (object(), object())
        with patch.object(asyncio, 'open_connection', new_callable=AsyncMock) as connect:
            connect.return_value = streams
            # The mock completes in one step. No loop or Windows socket pair is needed.
            coroutine = paired_relay.tunnel_open(context, HOST)
            with self.assertRaises(StopIteration) as done:
                coroutine.send(None)
            self.assertEqual(done.exception.value, streams)
            connect.assert_awaited_once_with('127.0.0.1', 28958, ssl=context, server_hostname=HOST)
