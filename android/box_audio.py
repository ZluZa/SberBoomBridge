"""Play only to the current Android system output, never select a speaker here."""
import asyncio
import contextlib
import errno
import io
import os
import tempfile

from receiver import LOCAL, child, pcm_blocks, spotify, spotify_binary, SpotifyKeyError
from sound import MusicFile, Equalizer
from tv_audio import notes

PIPE = LOCAL/'output.pcm'
AIR = LOCAL/'airplay1'
PUBLISHER = LOCAL.parent/'android'/'avahi-publish-service'
PORT = 7125


def support():
    return dict(output=PIPE.is_fifo(), spotify=bool(spotify_binary()), air1=AIR.is_file() and os.access(AIR, os.X_OK)
                and os.access(PUBLISHER, os.X_OK) and (LOCAL/'lan.conf').is_file())


class PCMFile(MusicFile):
    def _emit(self, encoder, frame):
        if frame is not None:
            data = bytes(self.eq.apply(frame).planes[0])[:3840]
            self._wait(self._output.put(data))


async def play(blocks, progress, pipe=PIPE):
    fd = None
    try:
        async for block in blocks:
            if len(block) != 3840:
                raise ValueError('PCM frame')
            async with asyncio.timeout(4):
                while fd is None:
                    try:
                        fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                    except OSError as e:
                        if e.errno != errno.ENXIO:
                            raise
                        await asyncio.sleep(.05)
                    else:
                        count = 0
                while True:
                    try:
                        if os.write(fd, block) != len(block):
                            raise OSError('Incomplete PCM write')
                        break
                    except BlockingIOError:
                        await asyncio.sleep(.005)
            count += 1
            progress(count)
    finally:
        if fd is not None:
            os.close(fd)


@contextlib.asynccontextmanager
async def airplay():
    # Keep the publisher scoped to this child, without changing Bridge's PATH.
    env = dict(os.environ, PATH=str(PUBLISHER.parent)+os.pathsep+os.environ['PATH'])
    with tempfile.NamedTemporaryFile('w', dir=LOCAL) as cfg:
        cfg.write('general = { name = "SberBox Bridge"; port = 7125; '
                  'mdns_backend = "external-avahi"; output_backend = "stdout"; volume_max_db = -9.0; };')
        cfg.flush()
        async with child(AIR, '-c', cfg.name, env=env) as proc:
            async with asyncio.timeout(5):
                while True:
                    if proc.returncode is not None:
                        raise RuntimeError('AirPlay')
                    try:
                        _, writer = await asyncio.open_connection('127.0.0.1', PORT)
                        writer.close()
                        await writer.wait_closed()
                        break
                    except OSError:
                        await asyncio.sleep(.2)
            yield proc.stdout


async def run(bridge, action, room, data):
    def update(n):
        bridge.frames = n
        bridge.status = 'Передача на аудиовыход SberBox.'
    try:
        if action in ('boxAir','boxSpotify'):
            air = action == 'boxAir'
            receiver = airplay() if air else spotify(name='SberBox Bridge')
            async with receiver as stream:
                reader = stream if air else stream[0]
                while True:
                    source = 'AirPlay' if air else 'Spotify'
                    bridge.status = f'В {source} выберите SberBox Bridge.'
                    bridge.frames = 0
                    async with contextlib.aclosing(pcm_blocks(reader, 1)) as blocks:
                        await play(Equalizer(room).stream(blocks), update)
        elif action == 'boxTest':
            await play(Equalizer(room).stream(notes()), update)
        elif action == 'boxFile':
            async with PCMFile(io.BytesIO(data), room) as frames:
                await play(frames, update)
        bridge.status = 'Передача на выход SberBox завершена.'
    except SpotifyKeyError as exc:
        bridge.status = str(exc)
    except Exception:
        bridge.status = 'Не удалось передать звук. Проверьте формат файла, приёмник и плеер Termux.'
