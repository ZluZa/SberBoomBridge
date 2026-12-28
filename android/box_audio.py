"""Play only to the current Android system output, never select a speaker here."""
import asyncio
import contextlib
import errno
import io
import os
import re
import secrets
from pathlib import Path
import tempfile

from android import connect
from receiver import LOCAL, child, pcm_blocks, SpotifyKeyError
from sound import MusicFile, Equalizer
from tv_audio import notes

PIPE = LOCAL/'output.pcm'
AIR = LOCAL/'airplay1'
PUBLISHER = LOCAL.parent/'android'/'avahi-publish-service'
PORT = 7125
# Compensation applied to sender timing, not a target end-to-end delay.
AIR_OFFSETS = {'stable': 0.0, 'fast': -0.10, 'minimum': -0.25}


def support():
    return dict(output=PIPE.is_fifo(), spotify=connect.installed(), air1=AIR.is_file() and os.access(AIR, os.X_OK)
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
async def airplay(latency):
    # Keep the publisher scoped to this child, without changing Bridge's PATH.
    env = dict(os.environ, PATH=str(PUBLISHER.parent)+os.pathsep+os.environ['PATH'])
    with tempfile.NamedTemporaryFile('w', dir=LOCAL) as cfg:
        # Android does not expose a hardware address. Wait for Shairport's own
        # 10 s interface lookup and for the RAOP announcement, not just TCP.
        ready = Path(cfg.name+'.ready')
        env['BRIDGE_RAOP_READY'] = str(ready)
        identity = LOCAL/'receiver.id'
        if not identity.exists():
            identity.write_text('02'+secrets.token_hex(5))
        value = identity.read_text().strip()
        if not re.fullmatch(r'02[0-9a-f]{10}', value):
            raise ValueError('Receiver ID')
        cfg.write('general = { name = "SberBox Bridge"; port = 7125; '
                  f'airplay_device_id = 0x{value}L; '
                  f'audio_backend_latency_offset_in_seconds = {AIR_OFFSETS[latency]:.3f}; '
                  'mdns_backend = "external-avahi"; output_backend = "stdout"; volume_max_db = -9.0; };')
        cfg.flush()
        async with contextlib.AsyncExitStack() as stack:
            stack.callback(ready.unlink, missing_ok=True)
            proc = await stack.enter_async_context(child(AIR, '-c', cfg.name, env=env))
            async with asyncio.timeout(30):
                while True:
                    if proc.returncode is not None:
                        raise RuntimeError('AirPlay')
                    if not ready.is_file():
                        await asyncio.sleep(.2)
                        continue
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
            receiver = airplay(room.air_latency) if air else connect.connect()
            async with receiver as reader:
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


class AutoAir:
    """One optional system receiver. Waiting never reserves the cast slot."""
    def __init__(self, bridge, path=LOCAL/'box-auto'):
        self.bridge, self.path = bridge, path
        self.key = self.note = ''
        self.task = None

    def start(self):
        try:
            self.key = self.path.read_text().strip()
        except OSError:
            return
        if not re.fullmatch('[a-f0-9]{16}', self.key):
            self.key = ''
            return
        self.task = asyncio.create_task(self.listen())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.key = self.note = ''

    async def configure(self, key, enable):
        if enable:
            tmp = self.path.with_suffix('.tmp')
            tmp.write_text(key)
            tmp.replace(self.path)
        else:
            self.path.unlink(missing_ok=True)
        await self.close()
        if enable:
            self.start()

    async def listen(self):
        b = self.bridge
        while True:
            try:
                self.note = 'Запускаю приёмник…'
                caps = support()
                if not caps['output'] or not caps['air1']:
                    raise RuntimeError()
                async with airplay(b.room(self.key).air_latency) as reader:
                    while True:
                        self.note = 'Готов · SberBox Bridge'
                        async with contextlib.aclosing(pcm_blocks(reader, 1)) as blocks:
                            first = await anext(blocks)
                            if b.lock.locked() or (b.task and not b.task.done()):
                                self.note = 'Сейчас занят другой источник'
                                async for _ in blocks:
                                    pass
                                continue
                            async def stream():
                                yield first
                                async for block in blocks:
                                    yield block
                            b.active, b.action, b.frames = self.key, 'boxAir', 0
                            self.note = 'Приём AirPlay'
                            def update(n):
                                b.frames = n
                                b.status = 'AirPlay · системный выход SberBox'
                            job = b.task = asyncio.create_task(play(
                                Equalizer(b.room(self.key)).stream(stream()), update))
                            try:
                                await job
                                b.status = 'Передача AirPlay завершена.'
                            except asyncio.CancelledError:
                                if asyncio.current_task().cancelling():
                                    if b.task is job:
                                        b.status = 'Автоприём AirPlay выключен.'
                                        b.frames = 0
                                        b.active = b.action = ''
                                    raise
                                break
            except Exception:
                self.note = 'Нет связи. Повтор через 15 секунд.'
                await asyncio.sleep(15)
