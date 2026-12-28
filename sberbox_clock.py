"""Measure clock sync with discovered speakers only. No account or audio session."""
import asyncio
import socket
import sys
from pathlib import Path

from speakers import CACHE, discover, private_address, recent

sys.path.append(str(Path(__file__).resolve().parent / '.local'))
from aiosber.sbercast import StarPtpClock


def speaker_endpoint(host):
    """Match only this LAN address and this peer during a single cast session."""
    peer = (private_address(host), 10001)

    async def open_endpoint(protocol):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(peer)
            local_ip = private_address(route.getsockname()[0])
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # StarOS shares the wildcard port. Replies always target 10001.
            # A connected UDP socket leaves unrelated peers with StarOS.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((local_ip, 10001))
            sock.connect(peer)
            sock.setblocking(False)
            transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: protocol, sock=sock)
            return transport
        except BaseException:
            sock.close()
            raise

    return open_endpoint


async def check():
    hints = [row['speaker']['ip'] for row in recent(CACHE).values()]
    found = {}
    for _ in range(3):
        for speaker in await discover(addresses=hints):
            found[speaker.identity] = speaker
        if found and len(found) >= len(hints):
            break
    print('Fresh StarOS devices:', len(found), flush=True)
    for index, speaker in enumerate(found.values(), 1):
        clock = StarPtpClock(endpoint_factory=speaker_endpoint(speaker.ip))
        try:
            lease = await clock.async_acquire(speaker.ip)
            try:
                print(index, 'samples', lease.estimate.samples, 'delay us', lease.estimate.delay_us)
            finally:
                await lease.async_close()
        except Exception as error:
            print(index, type(error).__name__, getattr(error, 'diagnostic_code', ''))
        finally:
            await clock.async_close()
    if not found:
        raise SystemExit('No current DNS-SD answers. Refresh discovery and try again.')


if __name__ == '__main__':
    asyncio.run(check())
