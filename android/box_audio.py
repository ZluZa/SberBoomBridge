"""Receive audio on SberBox and route it to one SberCast speaker or Android."""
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
from auto_inputs import audible, burst
from native_login import WindowError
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


async def output(bridge, key, blocks, cast):
    """The selected sink is exclusive. Never redirect a failed cast to Android."""
    if cast:
        speaker = bridge.speakers.get(key)
        if not bridge.backend or key not in bridge.account or not speaker:
            raise WindowError('Для передачи на колонку нужен вход в её Сбер ID.')
        bridge.status = 'Подключаю SberBoom по сети…'
        await bridge.play_airplay(speaker, blocks)
        return

    def update(n):
        bridge.frames = n
        bridge.status = 'Передача на аудиовыход SberBox.'
    await play(blocks, update)
    bridge.status = 'Передача на выход SberBox завершена.'


def failure(error, cast):
    if isinstance(error, SpotifyKeyError):
        return str(error)
    if cast:
        from bridge import explain
        if (getattr(error, 'diagnostic_code', '') or '').startswith('clock_'):
            return 'Не удалось синхронизировать часы SberBoom. Проверьте сеть и повторите.'
        return 'Передача на SberBoom остановлена. ' + explain(error)
    return 'Не удалось передать звук. Проверьте формат файла, приёмник и плеер Termux.'


async def streams(reader, cast):
    while True:
        async with contextlib.aclosing(pcm_blocks(reader, 1)) as blocks:
            if cast:
                # AirPlay may keep sending silence indefinitely while paused.
                # Wait for actual samples before taking over a speaker.
                async for first in blocks:
                    if audible(first):
                        async with contextlib.aclosing(burst(first, blocks)) as active:
                            yield active
                        break
            else:
                first = await anext(blocks)
                async def stream():
                    yield first
                    async for block in blocks:
                        yield block
                async with contextlib.aclosing(stream()) as active:
                    yield active


async def run(bridge, action, key, data, cast):
    room = bridge.room(key)
    try:
        if action in ('boxAir','boxSpotify'):
            air = action == 'boxAir'
            receiver = airplay('stable' if cast else room.air_latency) if air else connect.connect()
            async with receiver as reader, contextlib.aclosing(streams(reader, cast)) as incoming:
                source = 'AirPlay' if air else 'Spotify'
                while True:
                    bridge.status = f'В {source} выберите SberBox Bridge.'
                    bridge.frames = 0
                    blocks = await anext(incoming)
                    await output(bridge, key, Equalizer(room).stream(blocks), cast)
        elif action == 'boxTest':
            await output(bridge, key, Equalizer(room).stream(notes()), cast)
        elif action == 'boxFile':
            async with PCMFile(io.BytesIO(data), room) as frames:
                await output(bridge, key, frames, cast)
    except Exception as error:
        bridge.status = failure(error, cast)


class AutoAir:
    """One optional system receiver. Waiting never reserves the cast slot."""
    def __init__(self, bridge, path=LOCAL/'box-auto'):
        self.bridge, self.path = bridge, path
        self.key = self.note = ''
        self.task = None
        self.cast = False

    def start(self):
        try:
            value = self.path.read_text().strip()
            self.key = value.removeprefix('speaker:')
            self.cast = value.startswith('speaker:')
        except OSError:
            return
        if not re.fullmatch('[a-f0-9]{16}', self.key):
            self.key = ''
            self.cast = False
            return
        self.task = asyncio.create_task(self.listen())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.key = self.note = ''
        self.cast = False

    async def configure(self, key, enable, cast=False):
        if enable:
            tmp = self.path.with_suffix('.tmp')
            tmp.write_text(('speaker:' if cast else '') + key)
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
                if (not self.cast and not caps['output']) or not caps['air1']:
                    raise RuntimeError()
                room = b.room(self.key)
                async with airplay('stable' if self.cast else room.air_latency) as reader, \
                        contextlib.aclosing(streams(reader, self.cast)) as incoming:
                    while True:
                        self.note = 'Готов · SberBox Bridge'
                        blocks = await anext(incoming)
                        if b.lock.locked() or (b.task and not b.task.done()):
                            self.note = 'Сейчас занят другой источник'
                            async for _ in blocks:
                                pass
                            continue
                        b.active, b.action, b.frames = self.key, 'castAir' if self.cast else 'boxAir', 0
                        self.note = 'Приём AirPlay'
                        job = b.task = asyncio.create_task(output(
                            b, self.key, Equalizer(room).stream(blocks), self.cast))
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
                        except Exception as error:
                            b.status = failure(error, self.cast)
                            raise
            except Exception:
                self.note = 'Нет связи. Повтор через 15 секунд.'
                await asyncio.sleep(15)
