"""Room receivers. No system audio or microphone capture."""
import asyncio
import contextlib
import os
from pathlib import Path
import re
import sys
import tempfile
import av
from airplay_sender import AirPlaySender

LOCAL = Path(__file__).resolve().parent / '.local'
sys.path.append(str(LOCAL))
from aiosber.audio.stream import _encoder, PACKET_BYTES

NAME = 'SberBoom Bridge'
PORT = 7125
# kbit/s -> milliseconds. All profiles must fit 160 bytes per Opus packet.
AIRPLAY_FRAME_MS = {64:20, 128:10, 256:5}


@contextlib.asynccontextmanager
async def child(path, *args, stderr=asyncio.subprocess.DEVNULL, stdin=None, env=None):
    p = await asyncio.create_subprocess_exec(str(path), *args, stdout=asyncio.subprocess.PIPE,
                                              stderr=stderr, stdin=stdin,
                                              start_new_session=True, env=env)
    try:
        await asyncio.sleep(.45)
        if p.returncode is not None:
            raise RuntimeError(path.name)
        yield p
    finally:
        if p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                p.terminate()
            try:
                await asyncio.wait_for(p.communicate(), 2)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    p.kill()
                await p.communicate()


_clock_lock = asyncio.Lock()
_clock_stack = contextlib.AsyncExitStack()
_clock_users = 0


@contextlib.asynccontextmanager
async def shared_clock():
    """All local AirPlay 2 endpoints share the single UDP 319/320 listener."""
    global _clock_users
    async with _clock_lock:
        if not _clock_users:
            await _clock_stack.enter_async_context(child(LOCAL / 'nqptp/nqptp'))
        _clock_users += 1
    try:
        yield
    finally:
        async with _clock_lock:
            _clock_users -= 1
            if not _clock_users:
                await _clock_stack.aclose()


def receiver_name(label):
    # Never expand shairport's % substitutions or pass config syntax through.
    safe = ' '.join(re.sub(r'[^\w .()-]', ' ', label).split())
    return safe.encode()[:45].decode(errors='ignore').strip() or NAME


@contextlib.asynccontextmanager
async def receive(version, *, name=NAME, port=PORT, room_key=None):
    if version not in (1, 2):
        raise ValueError('AirPlay version')
    name = receiver_name(name)
    extra = ''
    if room_key is not None:
        if not re.fullmatch('[a-f0-9]{16}',room_key) or not PORT < port < PORT+100:
            raise ValueError('AirPlay room')
        extra = (f'nqptp_shared_memory_interface_name = "/nq-{room_key}"; '
                 f'airplay_device_id = 0x02{room_key[:10]}L; '
                 f'udp_port_base = {6100+(port-PORT)*12}; ')
    async with contextlib.AsyncExitStack() as stack:
        binary = LOCAL / f'airplay{version}'
        control = None
        if version == 2:
            await stack.enter_async_context(shared_clock())
            if os.access(LOCAL / 'airplay2-control', os.X_OK):
                binary = LOCAL / 'airplay2-control'
                control = AirPlaySender()
                stack.callback(control.socket.close)
                stack.callback(control.child.close)
        with tempfile.NamedTemporaryFile(mode='w', dir=LOCAL) as cfg:
            cfg.write(f'general = {{ name = "{name}"; port = {port}; {extra}'
                      'output_backend = "stdout"; volume_max_db = -9.0; };\n')
            if control:
                cfg.write('metadata = { enabled = "no"; };\n')
            cfg.flush()
            proc = await stack.enter_async_context(child(binary, '-c', cfg.name,
                                                        stdin=control.child if control else None))
            if control:
                await stack.enter_async_context(control.monitor())
            async with asyncio.timeout(4):
                while True:
                    if proc.returncode is not None:
                        raise RuntimeError('receiver')
                    try:
                        _, writer = await asyncio.open_connection('127.0.0.1', port)
                        writer.close()
                        await writer.wait_closed()
                        break
                    except OSError:
                        await asyncio.sleep(.15)
        yield proc.stdout, control


async def pcm_blocks(reader, version):
    """AirPlay PCM normalized to 20 ms, 48 kHz, stereo S16LE."""
    rate, width, fmt = (48000, 4, 's32') if version == 2 else (44100, 2, 's16')
    size = rate // 50
    resample = av.AudioResampler(format='s16', layout='stereo', rate=48000, frame_size=960)
    live = False
    while True:
        try:
            raw = await asyncio.wait_for(reader.readexactly(size * width * 2), 1.5 if live else None)
        except TimeoutError:
            return
        except asyncio.IncompleteReadError:
            if not live:
                raise RuntimeError('receiver')
            return
        live = True
        pcm = av.AudioFrame(format=fmt, layout='stereo', samples=size)
        pcm.sample_rate = rate
        pcm.planes[0].update(raw)
        for frame in resample.resample(pcm):
            yield bytes(frame.planes[0])[:frame.samples*4]


def music_encoder(bitrate):
    if bitrate == 64:
        return _encoder()
    if bitrate not in AIRPLAY_FRAME_MS:
        raise ValueError('Unsupported AirPlay bitrate')
    duration = AIRPLAY_FRAME_MS[bitrate]
    encoder = av.CodecContext.create('libopus','w')
    encoder.sample_rate = 48000
    encoder.layout = 'stereo'
    encoder.format = 's16'
    encoder.bit_rate = bitrate * 1000
    encoder.options = {'vbr':'off','frame_duration':str(duration),'application':'audio'}
    encoder.open()
    if encoder.frame_size != 48 * duration or encoder.bit_rate != bitrate * 1000:
        raise ValueError('Unexpected Opus profile')
    return encoder


async def encode_blocks(blocks,bitrate=64):
    encoder = music_encoder(bitrate)
    size = encoder.frame_size * 4
    async for data in blocks:
        if len(data) != 3840:
            raise ValueError('Expected 20 ms of PCM')
        for offset in range(0,len(data),size):
            frame = av.AudioFrame(format='s16', layout='stereo', samples=encoder.frame_size)
            frame.sample_rate = 48000
            frame.planes[0].update(data[offset:offset+size])
            for packet in encoder.encode(frame):
                if packet.size != PACKET_BYTES:
                    raise ValueError('Unexpected packet size')
                yield bytes(packet)


async def packets(reader, version):
    async with contextlib.aclosing(pcm_blocks(reader, version)) as blocks:
        async for packet in encode_blocks(blocks):
            yield packet


def spotify_binary():
    import shutil
    path = shutil.which('librespot') or '/opt/homebrew/bin/librespot'
    return Path(path) if os.access(path, os.X_OK) else None


class SpotifyKeyError(Exception):
    """Only a fixed message reaches the panel, never the player's raw log."""


async def watch_spotify(proc):
    # librespot 0.8 logs the failure before skipping to the next item.
    # End only this child to avoid consuming the rest of the user's queue.
    async for line in proc.stderr:
        if b'librespot_core::audio_key' in line and b'error audio key ' in line.lower():
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            return True
    return False


@contextlib.asynccontextmanager
async def spotify(*, name=NAME, env=None, port=None):
    binary = spotify_binary()
    if not binary:
        raise FileNotFoundError('librespot')
    discovery = ('--zeroconf-port',str(port)) if port is not None else ()
    async with child(binary, *discovery, '--name', receiver_name(name), '--backend', 'pipe', '--format', 'S16',
                     '--initial-volume', '35', '--disable-audio-cache',
                     '--disable-credential-cache', '--bitrate', '160',
                     env=env, stderr=asyncio.subprocess.PIPE) as proc:
        monitor = asyncio.create_task(watch_spotify(proc))
        try:
            # librespot pipe and AirPlay 1 both deliver S16 stereo at 44100 Hz.
            yield proc.stdout, ''
        except RuntimeError as error:
            if str(error) == 'receiver':
                await asyncio.wait({monitor}, timeout=.5)
                if monitor.done() and monitor.result():
                    raise SpotifyKeyError('Spotify не выдал librespot ключ трека. Приёмник остановлен, чтобы не переключать треки.') from None
            raise
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
