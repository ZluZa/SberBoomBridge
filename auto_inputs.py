"""Persistent, per-room inputs. Only real audio can claim the shared cast slot."""
import asyncio
import contextlib
import json
import re
import time

from receiver import (LOCAL, PORT, SpotifyKeyError, pcm_blocks,
                      receive, receiver_name, spotify, spotify_binary)

SETTINGS = LOCAL / 'inputs.json'
KINDS = ('air2', 'spotify', 'remote', 'airFull')


def read_settings(path):
    try:
        data = json.loads(path.read_text())
        return {key: set(kinds) for key,kinds in data.items()
                if re.fullmatch('[a-f0-9]{16}',key) and isinstance(kinds,list)
                and all(k in KINDS for k in kinds)}
    except (OSError,ValueError,TypeError,AttributeError):
        return {}


def audible(block):
    # Reject silence and very low level rounding noise from the resampler.
    return any(abs(v) > 8 for v in memoryview(block).cast('h'))


async def burst(first, blocks):
    yield first
    quiet = 0
    async for block in blocks:
        quiet = 0 if audible(block) else quiet+1
        if quiet >= 100:
            return
        yield block


class AutoInputs:
    def __init__(self, bridge, path=None):
        self.b = bridge
        self.path = path
        self.settings = read_settings(path) if path else {}
        self.jobs = {}
        self.states = {}
        self.retry = {}
        self.names = {}
        self.ports = {}
        self.loaded = set()
        self.paused = False
        self.monitor = None
        self.casting = None

    def enabled(self, key, kind):
        return kind in self.settings.get(key, ())

    def configure(self, key, kind, enabled):
        if kind not in KINDS or type(enabled) is not bool or not self.path:
            raise ValueError()
        options = self.settings.get(key,set()).copy()
        if enabled:
            options.add(kind)
        else:
            options.discard(kind)
        updated = {**self.settings,key:options}
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps({k:sorted(v) for k,v in updated.items()}))
        tmp.replace(self.path)
        self.settings = updated
        self.retry.pop((key,kind),None)
        self.states.pop((key,kind),None)
        if kind == 'remote':
            self.loaded.discard(key)
            if enabled:
                self.paused = False

    def snapshot(self, key):
        return dict(name=self.names.get(key,''), enabled=sorted(self.settings.get(key,())),
                    air2=self.states.get((key,'air2'),''),spotify=self.states.get((key,'spotify'),''))

    async def close(self):
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor,return_exceptions=True)
            self.monitor = None
        await self.remove(list(self.jobs))
        self.states.clear()
        self.retry.clear()

    async def remove(self, ids):
        tasks = [self.jobs.pop(i) for i in ids]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)

    async def watch(self):
        while True:
            if not self.b.lock.locked():
                await self.sync()
            await asyncio.sleep(1)

    def resume_remote(self, key, speaker):
        b = self.b
        if self.paused or not self.enabled(key,'remote') or b.remotes.running(key):
            return
        if b.task and not b.task.done() and (not b.active or b.active==key):
            return
        remote = b.remotes.items.get(key)
        has_key = remote and remote.auth is not None
        if not has_key and key in self.loaded:
            return
        now = time.monotonic()
        if now < self.retry.get((key,'remote'),0):
            return
        self.loaded.add(key)
        self.retry[key,'remote'] = now + 30
        b.remotes.resume(key,speaker)

    async def sync(self):
        b = self.b
        wanted = {}
        now = time.monotonic()
        for key in sorted(self.settings):
            speaker = b.speakers.get(key)
            if not speaker or not speaker.ip:
                continue
            self.resume_remote(key,speaker)
            if key in b.air_volume.saved and not b.lock.locked():
                await b.air_volume.restore(key,b.remotes.items.get(key),recovery=True)
            if not b.backend or key not in b.account:
                continue
            if key not in self.ports:
                self.ports[key] = PORT+1+len(self.ports)
            name = receiver_name(b.room(key).label or speaker.name)
            if (any(k != key and v.casefold()==name.casefold() for k,v in self.names.items())
                    or name.casefold() in (v.casefold() for v in wanted.values())):
                name = receiver_name(name.encode()[:34].decode(errors='ignore')+' '+key[:5])
            for kind in ('air2','spotify'):
                if self.enabled(key,kind):
                    wanted[key,kind] = name
        obsolete = [i for i,t in self.jobs.items() if t.done() or
                    (self.casting != i and (i not in wanted or wanted[i]!=self.names.get(i[0])))]
        if obsolete:
            await self.remove(obsolete)
        for i,name in wanted.items():
            key,kind = i
            if i in self.jobs or self.retry.get(i,0)>now or not self.enabled(key,kind) or not b.backend:
                continue
            if kind=='spotify' and not spotify_binary():
                self.states[i] = 'Нужно установить librespot'
                continue
            self.names[key] = name
            self.states[i] = 'Запуск…'
            self.jobs[i] = asyncio.create_task(self.listen(key,kind,name))
        for i in list(self.states):
            if i not in wanted:
                self.states.pop(i,None)

    async def listen(self,key,kind,name):
        i = key,kind
        try:
            receiver = (receive(2,name=name,port=self.ports[key],room_key=key)
                        if kind=='air2' else spotify(name=name))
            async with receiver as (reader,control), self.b.sender(key,control):
                while True:
                    self.states[i] = 'Готов'
                    async with contextlib.aclosing(pcm_blocks(reader,2 if kind=='air2' else 1)) as blocks:
                        async for block in blocks:
                            if audible(block):
                                await self.claim(key,kind,burst(block,blocks))
                                break
        except InputBusy:
            self.states[i] = 'Занято. Подключитесь снова'
            self.retry[i] = time.monotonic()+4
        except SpotifyKeyError as error:
            self.states[i] = str(error)
            self.retry[i] = float('inf')
        except Exception:
            self.states[i] = 'Нет связи. Повтор через 15 с'
            self.retry[i] = time.monotonic()+15

    async def claim(self,key,kind,stream):
        b = self.b
        i = key,kind
        # A concurrent slider update or an automatic reconnect should not
        # reject the first audio frame. Never displace an existing stream.
        until = time.monotonic()+3
        while time.monotonic()<until and not (b.task and not b.task.done()):
            remote = b.remotes.items.get(key)
            if not b.lock.locked() and not (remote and remote.phase in ('connecting','reading')):
                break
            await asyncio.sleep(.05)
        if b.lock.locked() or (b.task and not b.task.done()) or self.casting:
            raise InputBusy()
        speaker = b.speakers.get(key)
        r = b.remotes.items.get(key)
        if (not self.enabled(key,kind) or not b.backend or key not in b.account or not speaker
                or not speaker.ip or (r and r.running and not r.ready)):
            raise InputBusy()
        self.casting = i
        self.states[i] = 'Передача'
        b.active, b.action, b.frames = key,kind,0
        b.status = 'Подключаю колонку…'
        b.task = asyncio.create_task(b.cast_input(key,speaker,stream))
        try:
            await b.task
        finally:
            self.casting = None
            self.retry.pop((key,'remote'),None)

class InputBusy(Exception):
    pass
