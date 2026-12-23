r"""Run with .venv\Scripts\python.exe -B -m field02.check_mqtt on the Windows PC.

Use only a fresh loopback broker and disposable test identities. Never load a
field session, start the application or relay, or publish control messages.
"""
from contextlib import ExitStack
import ctypes
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import tempfile
import time

import paho.mqtt.client as mqtt

from server.field_station import guard_broker
from server.integrated_station import _check_session


ROOT = Path(__file__).resolve().parents[1]
BROKER = ROOT / '.venv/mqtt-tools/mosquitto.exe'
HOST = '127.0.0.1'
REPORTS = tuple('agv/physical-2/' + k for k in ('state', 'event', 'obs', 'conn'))
HIDDEN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def listener_owners(port):
    """Check Windows' IPv4 listener table without connecting to an unowned port."""
    size = ctypes.c_ulong()
    get = ctypes.WinDLL('iphlpapi').GetExtendedTcpTable
    buf = None
    while True:
        # TCP_TABLE_OWNER_PID_LISTENER, MIB_TCPROW_OWNER_PID (six DWORDs).
        result = get(buf, ctypes.byref(size), False, socket.AF_INET, 3, 0)
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
        buf = ctypes.create_string_buffer(size.value)
    require(result == 0 and buf is not None, 'could not inspect owned listener')
    count = struct.unpack_from('<I', buf)[0]
    rows = struct.iter_unpack('<I4sIIII', buf.raw[4:4 + count * 24])
    return {(socket.inet_ntoa(addr), pid) for _, addr, p, _, _, pid in rows
            if socket.ntohs(p & 0xffff) == port}


def prepare(folder):
    # Reserve an unused port during certificate generation. 8790 is metadata
    # only. There is no HTTP listener or connection in this check.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserve:
        reserve.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        reserve.bind((HOST, 0))
        port = reserve.getsockname()[1]
        require(port not in (1883, 8790, 8883, 28949, 28959), 'dedicated port required')
        subprocess.run([
            'pwsh.exe', '-NoProfile', '-NonInteractive', '-File',
            str(ROOT / 'server/New-TransitSession.ps1'), '-OutputDir', str(folder),
            '-TeamServe', '-Slot', '02', '-EditorPort', '8790', '-BrokerIP', HOST, '-Port', str(port),
        ], check=True, timeout=40, creationflags=HIDDEN, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        cfg = json.loads((folder / 'session.json').read_bytes())
        require((cfg['host'], cfg['port'], cfg['editor_port']) == (HOST, port, 8790),
                'unexpected loopback configuration')
        _check_session(folder, cfg, '02')
        try:
            _check_session(folder, cfg, '01')
        except ValueError:
            return port
        raise RuntimeError('wrong slot accepted')


def wait_until(done, message, clients=()):
    end = time.monotonic() + 6
    while not done():
        require(time.monotonic() < end, message)
        if not clients:
            time.sleep(.05)
        for client in clients:
            require(client.loop(timeout=.025) == mqtt.MQTT_ERR_SUCCESS, 'test client disconnected')


def verify_no_anonymous_client(folder, port):
    ctx = ssl.create_default_context(cafile=str(folder / 'ca.crt'))
    # TLS 1.2 delivers a synchronous client-certificate rejection.
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    with socket.create_connection((HOST, port), timeout=4) as sock:
        try:
            with ctx.wrap_socket(sock, server_hostname=HOST):
                raise RuntimeError('missing client certificate accepted')
        except ssl.SSLError as exc:
            require(exc.reason in ('SSLV3_ALERT_HANDSHAKE_FAILURE', 'TLSV13_ALERT_CERTIFICATE_REQUIRED'),
                    'unexpected certificate failure')


def exercise(folder, port):
    clients, ready, received, acks = [], {}, [], {}
    with ExitStack() as stack:
        for ident, topics in [('server', REPORTS), ('receiver', ('agv/physical-2/order',
                                                                'agv/physical-2/hold'))]:
            peer = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5,
                               client_id='test-' + ident, reconnect_on_failure=False)
            peer.tls_set(*(str(folder / name) for name in ('ca.crt', ident + '.crt', ident + '.key')))
            peer.on_subscribe = lambda c, u, mid, codes, props: ready.update({c: [r.value for r in codes]})
            peer.on_message = lambda c, u, msg: received.append((c, msg.topic, msg.payload))
            peer.on_publish = lambda c, u, mid, code, props: acks.update({mid: code.value})
            peer.connect(HOST, port, keepalive=15)
            stack.callback(peer.disconnect)
            clients.append(peer)
            wait_until(peer.is_connected, 'mTLS MQTT connection failed', clients)
            peer.subscribe([(topic, 1) for topic in topics])
            wait_until(lambda: peer in ready, 'subscription timeout', clients)
            require(ready[peer] == [1] * len(topics), 'subscription rejected')
        server, receiver = clients
        verify_no_anonymous_client(folder, port)

        # These are the only publications. The extra telemetry report must be
        # rejected by the isolated ACL (MQTT 5 PUBACK 0x87, Not authorized).
        payload = b'{"loopback_check":true}'
        for topic in REPORTS + ('agv/physical-1/state',):
            info = receiver.publish(topic, payload, qos=1, retain=False)
            require(info.rc == mqtt.MQTT_ERR_SUCCESS, 'telemetry publish failed')
            wait_until(lambda: info.mid in acks, 'PUBACK timeout', clients)
            require(acks[info.mid] == (0 if topic in REPORTS else 0x87), 'unexpected MQTT ACL result')
        wait_until(lambda: len(received) >= len(REPORTS), 'telemetry timeout', clients)
        require(received == [(server, t, payload) for t in REPORTS], 'unexpected telemetry')


def run():
    require(os.name == 'nt' and BROKER.is_file(), 'Windows Mosquitto installation required')
    with tempfile.TemporaryDirectory(prefix='agv02-mqtt-') as tmp:
        folder = Path(tmp) / 'session'
        port = prepare(folder)
        log = folder / 'broker.log'
        job = None
        with log.open('xb') as output:
            process = subprocess.Popen([str(BROKER), '-c', 'mosquitto.conf'], cwd=folder,
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                       creationflags=HIDDEN)
            try:
                job = guard_broker(process)
                owned = {(HOST, process.pid)}
                wait_until(lambda: process.poll() is not None or listener_owners(port) == owned,
                           'broker startup timeout')
                require(process.poll() is None, 'broker startup failed')
                exercise(folder, port)
            finally:
                if job:
                    ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(job))
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
                wait_until(lambda: not listener_owners(port), 'listener shutdown unverified')
    return port


if __name__ == '__main__':
    os.environ['NO_PROXY'] = '*'
    os.environ.pop('SSLKEYLOGFILE', None)
    try:
        checked_port = run()
    except Exception as error:
        # Never echo session contents, exception arguments from external tools,
        # broker logs, certificates or key material.
        raise SystemExit(str(error) if type(error) is RuntimeError else type(error).__name__) from None
    print('PASS physical-2 127.0.0.1:%d  slot=02 mTLS=checked reports=4 wrong_slot=denied '
          'control_publishes=0 listener=closed temporary_session=removed' % checked_port)
