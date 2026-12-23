"""Only the attended 02D web session uses the loopback SSH forward."""
import asyncio
import contextlib
import hashlib
import ipaddress
import os
from pathlib import Path
import select
import ssl
import subprocess
import sys


def tunnel_args(host):
    if not isinstance(host, str):
        raise ValueError('invalid broker address')
    ip = ipaddress.IPv4Address(host)
    if (str(ip) != host or ip.is_loopback or ip.is_unspecified or ip.is_multicast
            or ip.is_reserved or ip.is_link_local):
        raise ValueError('invalid broker address')
    return ['-o', 'ExitOnForwardFailure=yes', '-R', '127.0.0.1:28958:' + host + ':28949']


def tunnel_context():
    context = ssl.create_default_context(cafile='ca.crt')
    context.load_cert_chain('receiver.crt', 'receiver.key')
    return context


async def tunnel_open(context, host):
    # The TCP endpoint is local; the certificate must still identify the PC.
    return await asyncio.open_connection('127.0.0.1', 28958, ssl=context, server_hostname=host)


async def _copy_stream(src, dst):
    while True:
        chunk = await src.read(16384)
        if not chunk:
            return
        dst.write(chunk)
        await dst.drain()


async def _tunnel_pair(context, host, reader, writer):
    peer = None
    jobs = []
    try:
        receive, peer = await asyncio.wait_for(tunnel_open(context, host), 8.)
        jobs = [asyncio.ensure_future(_copy_stream(reader, peer)),
                asyncio.ensure_future(_copy_stream(receive, writer))]
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, asyncio.TimeoutError) as exc:
        print('FIELD_TUNNEL',type(exc).__name__,getattr(exc,'reason','-'),file=sys.stderr,flush=True)
    finally:
        writer.close()
        if peer is not None:
            peer.close()
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)


def tunnel_main(host):
    from functools import partial
    tunnel_args(host)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    handler = partial(_tunnel_pair, tunnel_context(), host)
    server = loop.run_until_complete(asyncio.start_server(handler, '127.0.0.1', 28959))
    print('ready', flush=True)
    try:
        loop.run_forever()
    finally:
        server.close()
        loop.run_until_complete(server.wait_closed())
        loop.close()


def verify_mqtt_subscriptions(trial, link=None):
    """Check order and hold grants before touching the camera or the motors."""
    import re
    import time
    import paho.mqtt.client as mqtt

    if type(trial) is not str or not re.fullmatch('[a-f0-9]{32}',trial):
        raise ValueError('invalid receiver trial')
    client=link.c if link is not None else mqtt.Client(client_id='probe-'+trial[:12],clean_session=True)
    accepted=[]
    pending=None
    verified=False

    def connected(c,user,flags,rc):
        nonlocal pending
        if rc!=0 or pending is not None:
            raise RuntimeError('unexpected receiver probe connection')
        accepted.append((c,user,flags,rc))
        rc,pending=c.subscribe([('agv/physical-2/order',1),('agv/physical-2/hold',1)])
        if rc!=0 or type(pending) is not int or pending<=0:
            raise RuntimeError('receiver probe subscription failed')

    def subscribed(c,user,mid,qos):
        nonlocal verified
        if (verified or pending is None or mid!=pending or list(qos)!=[1,1]
                or any(type(value) is not int for value in qos)):
            raise RuntimeError('receiver probe needs two matching QoS1 grants')
        verified=True

    def unexpected(c,user,message):
        raise RuntimeError('unexpected message during receiver probe')

    client.on_connect=connected
    client.on_subscribe=subscribed
    client.on_message=unexpected
    deadline=time.monotonic()+10.
    try:
        if client.connect('127.0.0.1',28959,keepalive=8)!=0:
            raise RuntimeError('receiver probe connection failed')
        while not verified:
            if time.monotonic()>=deadline or client.loop(timeout=.1)!=0:
                raise RuntimeError('receiver probe timeout or disconnect')
        # Reject a queued or retained command immediately following SUBACK.
        if client.loop(timeout=.1)!=0 or time.monotonic()>=deadline:
            raise RuntimeError('incomplete receiver probe')
    except BaseException:
        client.disconnect()
        raise
    if link is None:
        client.disconnect()
    print('FIELD_SUBSCRIBED '+trial,flush=True)
    if link is not None:
        return accepted[0]


def wait_station_link(link, accepted, stream, until, probe_only=False):
    """Service keepalive on the authenticated connection until the local inspection request."""
    import time
    c=link.c
    next_read=time.monotonic()+5.
    while time.monotonic()<until:
        if c.loop(timeout=.05)!=0 or link.disconnect_pending():
            raise RuntimeError('receiver probe lost')
        if select.select([stream],[],[],.12)[0]:
            if probe_only:
                raise RuntimeError('unexpected request while camera alignment blocked')
            return
        if probe_only and time.monotonic()>=next_read and time.monotonic()<until:
            return
    raise RuntimeError('operator verification expired')


def activate_station_link(link, accepted):
    """Deliver the actual CONNACK to the team client only after local verification."""
    c=link.c
    if accepted[0] is not c or accepted[-1]!=0 or link.disconnect_pending() or c.loop(timeout=.05)!=0:
        raise RuntimeError('receiver probe lost')
    c.on_connect=link._on_connect
    c.on_message=link._on_message
    c.on_subscribe=link._on_subscribe
    link._on_connect(*accepted)
    c.loop_start()


@contextlib.contextmanager
def paired_relay(hashes):
    parent=Path.cwd().parent
    if (parent.resolve()!=parent or parent.stat().st_uid!=os.getuid()
            or set(hashes)!={'ca.crt','receiver.crt','relay.py'}):
        raise RuntimeError('invalid relay folder')
    for name,expected in hashes.items():
        path=parent/name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
            raise RuntimeError('relay changed')
    identity=parent/'receiver.key'
    if (not identity.is_file() or identity.is_symlink() or identity.stat().st_uid!=os.getuid()
            or identity.stat().st_mode & 0o077):
        raise RuntimeError('check receiver key permissions')
    args = [sys.executable, '-IBu', 'relay.py', 'receiver.key']
    if globals().get('WEB_OPERATOR'):
        host = globals()['TUNNEL_HOST']
        tunnel_args(host)
        args = [sys.executable, '-IBu', '-c', globals()['TUNNEL_SOURCE'], host]
    with subprocess.Popen(args,cwd=str(parent),
                          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE) as child:
        try:
            if (not select.select([child.stdout],[],[],8.)[0] or
                    child.stdout.readline().strip()!=b'ready' or child.poll() is not None):
                raise RuntimeError('paired relay unavailable; check 31 and port 28959')
            print('Local relay ready. Awaiting operator and MQTT checks.',flush=True)
            yield
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
