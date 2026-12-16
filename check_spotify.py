"""Announce Spotify briefly without playing or opening a speaker session."""
import asyncio
from receiver import spotify, NAME


async def check():
    async with spotify() as (reader, _):
        proc = await asyncio.create_subprocess_exec('/usr/bin/dns-sd','-B','_spotify-connect._tcp',
            'local.', stdout=asyncio.subprocess.PIPE)
        try:
            await asyncio.sleep(4)
        finally:
            if proc.returncode is None:
                proc.terminate()
            output,_ = await proc.communicate()
        print('Spotify Connect in Bonjour:', NAME.encode() in output,
              'receiver alive:', not reader.at_eof(), 'browse output bytes:', len(output))
        if NAME.encode() not in output or reader.at_eof():
            raise SystemExit(1)


if __name__ == '__main__':
    asyncio.run(check())
