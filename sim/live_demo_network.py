"""Transport settings for the test-owned live camera and robot peers."""
import ipaddress
import os
from pathlib import Path


PRIVATE_NETWORKS = tuple(ipaddress.ip_network(network) for network in
                         ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def isolated_mqtt_settings(host, *, tls=False, env=None):
    """On a LAN, require the test broker's TLS certificate and credentials."""
    address = ipaddress.IPv4Address(host)
    loopback = address == ipaddress.IPv4Address('127.0.0.1')
    if not loopback and not any(address in network for network in PRIVATE_NETWORKS):
        raise ValueError('use a literal private address for the test-owned MQTT broker')
    if not tls:
        if not loopback:
            raise ValueError('LAN test MQTT requires TLS and dedicated credentials')
        return {'host': str(address), 'username': None, 'password': None, 'tls_ca': None}
    env = os.environ if env is None else env
    values = {name.lower(): env.get('MQTT_' + name) for name in ('USERNAME', 'PASSWORD', 'TLS_CA')}
    if not all(values.values()) or not Path(values['tls_ca']).is_file():
        raise ValueError('authenticated test MQTT requires username, password and a CA certificate')
    return {'host': str(address), **values}
