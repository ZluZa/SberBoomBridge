"""Run Raspotify's Avahi-only armhf build without a system bus or daemon."""
import asyncio
import contextlib
import os
import socket
import tempfile

import aiohttp
from zeroconf import IPVersion, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

from android.lan import home_interface
from receiver import LOCAL, child, spotify, spotify_binary

ROOT = LOCAL / 'connect' / 'usr'
BUS = ROOT / 'bin/dbus-daemon'
CONFIG = ROOT / 'share/dbus-1/session.conf'
NAME = 'SberBox Bridge'
PORT = 7126


def installed():
    return bool(spotify_binary() and os.access(BUS, os.X_OK) and CONFIG.is_file()
                and (LOCAL/'lan.conf').is_file())


def record(ip):
    kind = '_spotify-connect._tcp.local.'
    return ServiceInfo(kind, NAME+'.'+kind, addresses=[socket.inet_aton(ip)],
                       port=PORT, properties={'VERSION':'1.0', 'CPath':'/'},
                       server='sberbox-music.local.')


async def ready(reader):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as client:
        async with asyncio.timeout(12):
            while not reader.at_eof():
                try:
                    async with client.get(f'http://127.0.0.1:{PORT}/?action=getInfo',
                                          allow_redirects=False) as response:
                        data = await response.json(content_type=None)
                        if (response.status == 200 and data.get('remoteName') == NAME
                                and data.get('status') == 101):
                            return
                        raise RuntimeError('Unexpected receiver')
                except aiohttp.ClientConnectionError:
                    await asyncio.sleep(.2)
    raise RuntimeError('receiver')


@contextlib.asynccontextmanager
async def connect():
    ip = str(home_interface((LOCAL/'lan.conf').read_text().strip()).ip)
    # This build exits if there is no bus. Scope the socket and both processes
    # to this one playback request. Python handles the actual LAN announcement.
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        address = 'unix:path='+tmp+'/bus'
        env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=address)
        libs = str(ROOT/'lib/arm-linux-gnueabihf')
        async with child(BUS, '--config-file='+str(CONFIG), '--address='+address,
                         '--nofork', '--nopidfile', env=dict(env, LD_LIBRARY_PATH=libs)), \
                spotify(name=NAME, env=env, port=PORT) as stream:
            await ready(stream[0])
            info = record(ip)
            async with AsyncZeroconf(interfaces=[ip], ip_version=IPVersion.V4Only) as zc:
                try:
                    await zc.async_register_service(info)
                    yield stream[0]
                finally:
                    await zc.async_unregister_service(info)
