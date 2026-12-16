import asyncio
import sys
sys.path.append('.local')
from speakers import discover
from aiosber.sbercast import StarPtpClock

async def check():
    speakers = await discover()
    print('SberBoom:',len(speakers))
    for speaker in speakers:
        print(speaker)
        clock = StarPtpClock()
        try:
            lease = await clock.async_acquire(speaker.ip)
            print('Clock samples, delay (us)',lease.estimate.samples,lease.estimate.delay_us)
            await lease.async_close()
        except Exception as e:
            print(type(e).__name__, getattr(e,'code',''))
        finally:
            await clock.async_close()
if __name__ == '__main__':
    asyncio.run(check())
