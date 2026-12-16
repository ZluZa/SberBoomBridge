"""Private stdin/stdout to the Bridge macOS Keychain helper."""
import asyncio
from pathlib import Path

HELPER = Path(__file__).resolve().parent / '.local' / 'RemoteKeys'


async def item(action, account, payload=b''):
    proc = await asyncio.create_subprocess_exec(
        str(HELPER), action, account, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(45):
            data, _ = await proc.communicate(payload)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode == 3 and action in ('load', 'delete'):
        return None
    if proc.returncode:
        raise OSError('Keychain')
    return data
