"""Opt-in short Salute trials. No panel password, cookies or HTTP forwarding."""
import asyncio
import secrets
import time

from aiohttp import web
from salute_cast_trial import VoiceQuestions, run_trial


class BoxQuestions(VoiceQuestions):
    def __init__(self, bridge, key, model, generation):
        # The CLI talks HTTP. Here the same bounded receiver runs in the Bridge process.
        self.bridge = bridge
        self.key = key
        self.room = key
        self.model = model
        self.generation = generation
        self.session = bridge.speech_session
        self.path = '/salute/' + secrets.token_urlsafe(32)
        self.http = self.task = None
        self.init_window()
        self.result = ''

    def valid(self):
        b = self.bridge
        session = b.chatgpt.session
        return (b.backend and b.speech_session == self.session and session
                and self.generation == session.generation and self.model in session.models
                and self.key in b.account and self.key in b.speakers and b.speakers[self.key].ip)

    def available(self):
        b = self.bridge
        return (self.valid() and not b.lock.locked() and (not b.task or b.task.done())
                and not b.ask_lock.locked() and not b.chatgpt.lock.locked() and not b.chatgpt.pending)

    async def prepare(self):
        if not self.available():
            raise RuntimeError('Unavailable')

    async def speak(self, question):
        b = self.bridge
        self.result = 'Получаю ответ…'
        try:
            if not self.available():
                raise RuntimeError()
            start = time.monotonic()
            async with b.ask_lock, b.chatgpt.lock:
                answer = await b.chatgpt.ask(question, self.model, self.generation)
            await asyncio.sleep(max(0, 3.5 - (time.monotonic()-start)))
            if (not self.available() or time.monotonic() >= self.expires
                    or not isinstance(answer, str) or not 0 < len(answer.strip()) <= 1000):
                raise RuntimeError()
            async with b.lock:
                b.active, b.action = self.key, 'speak'
                b.task = asyncio.create_task(b.run('speak', b.speakers[self.key], answer))
                job = b.task
            await job
            if b.status != 'Колонка приняла текст для озвучки.':
                raise RuntimeError()
            self.result = b.status
            return True
        except Exception:
            self.result = 'Ответ не отправлен. Проверьте подключения и занятость колонки.'
            return False


class VoicePanel:
    def __init__(self, bridge):
        self.bridge = bridge
        self.task = self.trial = None
        self.code = self.note = ''

    @property
    def running(self):
        return bool(self.task and not self.task.done())

    def status(self):
        t = self.trial if self.running else None
        return dict(running=bool(t), ready=bool(t and self.code), room=t.key if t else '',
                    left=len(t.tickets)-len(t.used) if t else 0,
                    seconds=max(0, int(t.expires-time.monotonic())) if t else 0,
                    message=t.result if t else self.note)

    def publish(self, code):
        self.code = code

    async def run(self, trial):
        try:
            await run_trial(trial, True, self.publish)
            self.note = trial.result or 'Проверка завершена. Временный доступ закрыт.'
        except Exception:
            self.note = 'Не удалось запустить проверку. Проверьте подключение и ключ localhost.run.'
        finally:
            self.code = ''

    async def close(self):
        if self.running:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = self.trial = None
        self.note = self.code = ''

    async def handle(self, data, key):
        action = data.get('action')
        if action == 'stop':
            await self.close()
        elif action == 'start':
            if self.running:
                raise web.HTTPConflict()
            if data.get('confirmed') is not True:
                raise web.HTTPPreconditionRequired(text='Подтвердите временный доступ.')
            if not isinstance(data.get('model'), str):
                raise web.HTTPBadRequest()
            t = BoxQuestions(self.bridge, key, data['model'], data.get('generation'))
            if not t.available():
                raise web.HTTPBadRequest(text='Выберите свободную колонку и войдите в Сбер ID и ChatGPT.')
            self.trial = t
            self.task = asyncio.create_task(self.run(t))
        elif action == 'code':
            if not self.running or not self.code or not self.trial.valid():
                raise web.HTTPConflict()
            return web.json_response({'scenario':self.code})
        else:
            raise web.HTTPBadRequest()
        return web.json_response(self.status())
