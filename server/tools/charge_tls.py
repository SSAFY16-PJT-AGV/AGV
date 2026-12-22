"""Loopback-only TLS adapter for the Jetson's existing MQTT clients."""
import asyncio
import ssl
import sys

from functools import partial


async def copy(reader, writer):
    while True:
        chunk = await reader.read(16384)
        if not chunk:
            return
        writer.write(chunk)
        await writer.drain()


async def relay(context, reader, writer):
    peer = None
    try:
        receive, peer = await asyncio.wait_for(
            asyncio.open_connection('__BROKER_IP__', int('__BROKER_PORT__'), ssl=context,
                                    server_hostname='__BROKER_IP__'), 5)
        jobs = [asyncio.ensure_future(copy(reader, peer)),
                asyncio.ensure_future(copy(receive, writer))]
        done, pending = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for job in pending:
            job.cancel()
        for job in done:
            job.result()
    except (OSError, asyncio.TimeoutError) as error:
        print('transport failure', error)
    finally:
        writer.close()
        if peer:
            peer.close()


def main():
    context = ssl.create_default_context(cafile='ca.crt')
    context.load_cert_chain('receiver.crt', sys.argv[1])
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    server = loop.run_until_complete(asyncio.start_server(
        partial(relay, context), '127.0.0.1', 28959))
    print('ready')
    try:
        loop.run_forever()
    finally:
        server.close()
        loop.run_until_complete(server.wait_closed())
        loop.close()


if __name__ == '__main__':
    main()
