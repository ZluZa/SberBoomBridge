"""Temporarily change a paired speaker's physical level for a real AirPlay burst."""
import asyncio
import contextlib
import json
import re
import time


class AirPlayVolume:
    def __init__(self, path=None):
        self.path = path
        self.saved = {}
        self.active = set()
        self.notes = {}
        self.retry = {}
        self.can_save = True
        if path and path.exists():
            try:
                data = json.loads(path.read_text())
                self.saved = {key:v for key,v in data.items()
                              if re.fullmatch('[a-f0-9]{16}',key) and type(v) is int and 0<=v<100}
            except (OSError,ValueError,AttributeError):
                # Leave an unreadable journal intact and never raise the level.
                self.can_save = False

    def persist(self,key,level):
        saved = self.saved.copy()
        if level is None:
            saved.pop(key,None)
        else:
            saved[key] = level
        if self.path:
            tmp = self.path.with_suffix('.tmp')
            tmp.write_text(json.dumps(saved))
            tmp.replace(self.path)
        self.saved = saved

    @staticmethod
    async def read(remote):
        state = await remote.client.get_state()
        value = getattr(state,'volume_percent',None)
        if type(value) is not int or not 0<=value<=100:
            raise ValueError('Missing physical level')
        remote.apply_state(state)
        return value

    async def set_checked(self,remote,level):
        await remote.client.set_volume(level)
        for delay in (.12,.25,.4):
            await asyncio.sleep(delay)
            if await self.read(remote)==level:
                return
        raise OSError('Volume unconfirmed')

    async def restore(self,key,remote,*,recovery=False):
        if key not in self.saved or key in self.active:
            return
        if recovery and (not remote or not remote.ready or time.monotonic()<self.retry.get(key,0)):
            return
        self.active.add(key)
        try:
            target = self.saved[key]
            if not remote or not remote.ready:
                raise ConnectionError()
            async with asyncio.timeout(4), remote.io:
                # On normal exit, send the original level even if a recent
                # command is still propagating. After reconnect, respect any
                # later human adjustment.
                if not recovery or await self.read(remote)==100:
                    await self.set_checked(remote,target)
                self.persist(key,None)
                self.notes.pop(key,None)
                self.retry.pop(key,None)
        except Exception:
            self.notes[key] = 'Не удалось вернуть громкость. Повторю после подключения пульта.'
            self.retry[key] = time.monotonic()+5
        finally:
            self.active.discard(key)

    @contextlib.asynccontextmanager
    async def playback(self,key,remote,progress):
        self.notes.pop(key,None)
        if not self.can_save:
            self.notes[key] = 'Не удалось прочитать сохранённые уровни. Автогромкость отключена.'
            yield progress
            return
        if key in self.saved:
            await self.restore(key,remote,recovery=True)
        if not remote or not remote.ready or key in self.saved or key in self.active:
            self.notes[key] = ('Жду пульт, чтобы вернуть громкость колонки.' if key in self.saved else
                               'Громкость Bridge · для автогромкости подключите пульт.')
            yield progress
            return
        client = remote.client
        try:
            async with asyncio.timeout(2), remote.io:
                level = await self.read(remote)
        except Exception:
            self.notes[key] = 'Колонка не сообщила громкость. Уровень не изменён.'
            yield progress
            return
        if level==100:
            yield progress
            return

        async def raise_volume():
            try:
                async with asyncio.timeout(3), remote.io:
                    if not remote.ready or client is not remote.client or await self.read(remote)!=level:
                        self.notes[key] = 'Уровень изменился при подключении. Автогромкость пропущена.'
                        return
                    self.persist(key,level)
                    await self.set_checked(remote,100)
            except Exception:
                self.notes[key] = 'Не удалось подтвердить громкость 100%.'

        job = None
        def on_progress(n):
            nonlocal job
            progress(n)
            if n>0 and job is None:
                job = asyncio.create_task(raise_volume())

        self.active.add(key)
        try:
            yield on_progress
        finally:
            async def finish():
                if job:
                    if not job.done() and key not in self.saved:
                        job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
                self.active.discard(key)
                await self.restore(key,remote)
            cleanup = asyncio.create_task(finish())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
