"""Measure clock sync with discovered speakers only. No account or audio session."""
import asyncio
import sys
from pathlib import Path

from speakers import CACHE, discover, recent

sys.path.append(str(Path(__file__).resolve().parent / '.local'))
from aiosber.sbercast import StarPtpClock


async def ephemeral_endpoint(protocol):
    # Leave StarOS's local port alone. The speaker still receives on UDP 10001.
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: protocol, local_addr=('0.0.0.0', 0))
    return transport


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
        clock = StarPtpClock(endpoint_factory=ephemeral_endpoint)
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
