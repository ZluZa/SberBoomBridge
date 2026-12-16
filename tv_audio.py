"""Experimental shared audio output for an explicitly selected, authorized Android TV."""
import asyncio
import contextlib
import ipaddress
import math
import re
import secrets
import struct
from pathlib import Path

LOCAL = Path(__file__).resolve().parent / '.local'
FRAME = 960 * 4


class TVError(Exception):
    pass


def target(address):
    ip, _, port = address.partition(':')
    host = ipaddress.IPv4Address(ip)
    if not any(host in ipaddress.ip_network(net) for net in
               ['10.0.0.0/8','192.168.0.0/16','172.16.0.0/12']):
        raise ValueError('Нужен локальный IPv4 телевизора')
    port = int(port or '5555')
    if not 1 <= port <= 65535:
        raise ValueError('Неверный порт')
    return f'{host}:{port}'


def power_state(report):
    wake = re.search(r'^\s*mWakefulness=(\w+)', report, re.M)
    display = re.search(r'Display Power: state=(\w+)', report)
    if wake and wake[1] == 'Awake' and (not display or display[1] == 'ON'):
        return 'tv'
    if wake and wake[1] == 'Asleep' and (not display or display[1] == 'OFF'):
        return 'sleep'
    return 'unknown'


async def halt(proc):
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 1)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


class TV:
    def __init__(self,address):
        self.adb = ('adb','-s',target(address))
        self.abi = None

    async def command(self,*args,timeout=4):
        proc = await asyncio.create_subprocess_exec(*self.adb,*args,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        try:
            raw,_ = await asyncio.wait_for(proc.communicate(),timeout)
            if proc.returncode:
                raise TVError('Нет связи с выбранным ТВ по ADB.')
            return raw.decode(errors='replace').strip()
        finally:
            await halt(proc)

    async def verify(self):
        info = await self.command('shell',
            'getprop ro.build.version.sdk; getprop ro.product.cpu.abi; pm has-feature android.software.leanback')
        lines = info.splitlines()
        if len(lines)!=3 or lines[-1]!='true' or not lines[0].isdigit() or int(lines[0])<26:
            raise TVError('Требуется Android TV с API 26 или новее.')
        self.abi = {'arm64-v8a':'aarch64-linux-android','armeabi-v7a':'arm-linux-androideabi'}.get(lines[1])
        if not self.abi or not (LOCAL / ('player-'+self.abi)).is_file():
            raise TVError('Нет сборки плеера для этого процессора.')
        return lines[:2]

    async def power(self):
        try:
            return power_state(await self.command('shell','dumpsys power',timeout=2))
        except (TVError, OSError, TimeoutError):
            return 'unknown'

    async def play(self,blocks,on_progress):
        if not self.abi:
            await self.verify()
        if await self.power() != 'tv':
            raise TVError('ТВ не подтвердил, что включён.')
        path = '/data/local/tmp/sberboom-audio-' + secrets.token_hex(10)
        proc = None
        try:
            await self.command('push',str(LOCAL / ('player-'+self.abi)),path)
            await self.command('shell','chmod','700',path)
            proc = await asyncio.create_subprocess_exec(*self.adb,'shell','-T',path,
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            count = 0
            async for data in blocks:
                if len(data)!=FRAME:
                    raise TVError('Неверный размер звукового кадра.')
                proc.stdin.write(data)
                await asyncio.wait_for(proc.stdin.drain(),2)
                count+=1
                on_progress(count)
            proc.stdin.close()
            rc = await asyncio.wait_for(proc.wait(),4)
            if rc:
                raise TVError(f'Android не принял поток AAudio (код {rc}).')
        finally:
            if proc is not None:
                proc.stdin.close()
                await halt(proc)
            with contextlib.suppress(OSError,TimeoutError,TVError):
                await self.command('shell','rm','-f',path)


async def notes():
    # 2 quiet notes with soft edges in 0.9 seconds. Same signal for both channels.
    for block in range(45):
        buf=bytearray()
        for i in range(960):
            t=(block*960+i)/48000
            f,x=(523.25,t-.08) if t<.44 else (659.25,t-.5)
            level=max(0,min(1,x/.025,(.26-x)/.035))
            value=round(1900*level*math.sin(2*math.pi*f*x))
            buf.extend(struct.pack('<hh',value,value))
        yield bytes(buf)


async def check(address, test, remember=False):
    tv=TV(address)
    print('Android API, ABI:',await tv.verify())
    print('Power:',await tv.power())
    if test:
        await tv.play(notes(),lambda n:None)
        print('AAudio completed, 45 blocks')
    if remember:
        (LOCAL/'tv-address').write_text(target(address))


async def route_burst(tv, blocks, direct, progress, report, interval=1):
    """Select one output at a time. Never use SberCast to recover an ADB failure."""
    # Do not open an output before the sender actually supplies samples.
    iterator = aiter(blocks)
    first = await anext(iterator)
    queue = asyncio.Queue(maxsize=40)
    queue.put_nowait(first)
    ended = asyncio.Event()
    last = None

    async def pump():
        try:
            async for data in iterator:
                if queue.full():
                    queue.get_nowait()  # bound latency during switches
                queue.put_nowait(data)
        finally:
            ended.set()
            if not queue.full():
                queue.put_nowait(None)

    async def stream():
        while not ended.is_set() or not queue.empty():
            item = await queue.get()
            if item is None:
                break
            yield item

    async def shutdown(task):
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    source = asyncio.create_task(pump())
    sink = None
    try:
        while True:
            if source.done():
                await source
            if sink and sink.done():
                await sink
                return
            state = await tv.power()
            # A single positive wake report interrupts direct casting immediately.
            if state == 'tv':
                mode = 'tv'
            elif state == 'sleep' and last == 'sleep':
                mode = 'speaker'
            else:
                mode = 'pause'
            last = state
            if sink and sink.get_name() != mode:
                await shutdown(sink)
                sink = None
                while not queue.empty():
                    queue.get_nowait()
            if sink is None:
                report(mode)
                if ended.is_set() and (queue.empty() or mode=='pause'):
                    await source
                    return
                if mode=='tv':
                    sink = asyncio.create_task(tv.play(stream(),progress), name=mode)
                if mode=='speaker':
                    sink = asyncio.create_task(direct(stream()),name=mode)
                if mode=='pause':
                    while not queue.empty():
                        queue.get_nowait()
            if sink:
                done,_ = await asyncio.wait([sink],timeout=interval)
                if done:
                    await sink
                    if source.done():
                        await source
                    return
            else:
                await asyncio.wait([source],timeout=interval)
    finally:
        await shutdown(sink)
        await shutdown(source)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('address')
    parser.add_argument('--tone', action='store_true')
    parser.add_argument('--remember', action='store_true')
    args = parser.parse_args()
    try:
        asyncio.run(check(args.address, args.tone, args.remember))
    except (TVError, OSError, TimeoutError, ValueError) as error:
        raise SystemExit(str(error) or 'ТВ не ответил вовремя.') from None
