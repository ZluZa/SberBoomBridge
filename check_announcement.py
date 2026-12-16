"""Verify that the AirPlay 2 advertisement is discoverable locally, no audio."""
import asyncio
from receiver import receive, NAME

async def main():
    async with receive(2):
        p = await asyncio.create_subprocess_exec('/usr/bin/dns-sd','-B','_airplay._tcp','local.',
                                                 stdout=asyncio.subprocess.PIPE)
        try:
            await asyncio.sleep(4)
        finally:
            p.terminate()
            output,_ = await p.communicate()
        matched = [line for line in output.decode(errors='ignore').splitlines() if NAME in line]
        if not matched:
            raise RuntimeError('No AirPlay 2 announcement')
        print('AirPlay 2 advertisement:',len(matched),'interface(s)')
if __name__ == '__main__':
    asyncio.run(main())
