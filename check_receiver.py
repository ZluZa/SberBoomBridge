import asyncio
from receiver import receive, PORT

async def main():
    for version in (2,1):
        try:
            async with receive(version) as (reader, pin):
                await asyncio.sleep(1.3)
                r, w = await asyncio.open_connection('127.0.0.1', PORT)
                w.write(b'OPTIONS * RTSP/1.0\r\nCSeq: 1\r\n\r\n')
                await w.drain()
                reply = await asyncio.wait_for(r.readline(), 3)
                w.close()
                await w.wait_closed()
                print('AirPlay', version, reply[:40], flush=True)
        except Exception as e:
            print(version, type(e).__name__,str(e)[:45])
if __name__ == '__main__':
    asyncio.run(main())
