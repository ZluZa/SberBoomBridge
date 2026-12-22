"""Private Chat App webhook for the SberBox Bridge. Never proxy arbitrary panel routes."""
import argparse
import asyncio
import getpass
import hashlib
import ssl
import sys
import hmac
import json
import os
from pathlib import Path
import secrets
import time

from aiohttp import web
import httpx

from android.lan import home_interface

LOCAL = Path(__file__).resolve().parent / '.local'


def panel_options(root=LOCAL):
    """Use the installed panel certificate. Never send its password to the webhook."""
    iface = home_interface((root/'lan.conf').read_text().strip())
    origin = f'https://{iface.ip}:15183'
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(root/f'tls-{iface.ip}'/'cert.pem'))
    if not sys.stdin.isatty():
        raise RuntimeError('Откройте интерактивный терминал Debian для входа в панель.')
    password = getpass.getpass('Пароль панели Bridge на SberBox: ')
    if not password:
        raise ValueError('Нужен пароль панели.')
    return dict(base_url=origin,verify=ctx,auth=('bridge',password),
                headers={'Origin':origin,'X-Bridge':'local'})


PORT = 5184
WAIT = 4.5
MORE = 'Я ещё думаю. Через несколько секунд скажите «Ответ».'
READY = 'Связь с мостом есть. Для выхода скажите «Хватит».'
PROMPT = 'Слушаю ваш вопрос. Для выхода скажите «Хватит».'
RETRY = 'Не удалось получить ответ. Проверьте вход в ChatGPT в панели Bridge.'
POLL = {'ответ', 'готово', 'готов', 'ответ готов', 'скажи ответ', 'прочитай ответ'}


def private_file(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix('.' + secrets.token_hex(8))
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as f:
        f.write(value)
    os.replace(tmp, path)


def secret_path():
    file = LOCAL / 'salute-path'
    if not file.exists():
        private_file(file, '/salute/' + secrets.token_urlsafe(32))
    value = file.read_text().strip()
    if not value.startswith('/salute/') or len(value) < 48:
        raise ValueError('Некорректный адрес вебхука')
    return value


async def ask_bridge(question, model='', *, options):
    async with httpx.AsyncClient(**options, trust_env=False, timeout=100) as client:
        status = await client.post('/chatgpt', json={'action':'status'})
        if status.status_code == 409:
            return 'Bridge занят. Повторите вопрос чуть позже.'
        info = status.raise_for_status().json()
        if not info.get('active') or not info.get('models'):
            return RETRY
        model = model or next(iter(info['models']))
        if model not in info['models']:
            return 'Выбранная модель недоступна. Проверьте настройки навыка.'
        response = await client.post('/ask', json=dict(provider='chatgpt', question=question,
            model=model, generation=info['generation']))
        if response.status_code == 409:
            return 'Bridge занят. Повторите вопрос чуть позже.'
        return response.raise_for_status().json()['answer']


def parse(data):
    sid, mid, who = data['sessionId'], data['messageId'], data['uuid']
    payload = data['payload']
    if not isinstance(who, dict) or not isinstance(payload, dict) or not isinstance(sid,str) or not sid:
        raise ValueError()
    if type(mid) not in (str,int) or data['messageName'] not in ('MESSAGE_TO_SKILL','RUN_APP','CLOSE_APP'):
        raise ValueError()
    project = payload.get('app_info',{}).get('projectId')
    user = who.get('sub') or who.get('userId')
    if not isinstance(project,str) or not project or type(user) not in (int,str) or not user:
        raise ValueError()
    device = payload.get('device',{}).get('devicesId') or sid
    if not isinstance(device,str):
        raise ValueError()
    owner = hashlib.sha256(json.dumps([project,user]).encode()).hexdigest()
    text = payload.get('message',{}).get('original_text','')
    if not isinstance(text,str) or len(text) > 2000:
        raise ValueError()
    return owner, device, text.strip()


def reply(data, text, listen=False):
    text = ' '.join(text.split())[:1000]
    sender = {k:v for k,v in data['uuid'].items() if k in ('userChannel','sub','userId')
              and type(v) in (str,int)}
    body = dict(sessionId=data['sessionId'], messageId=data['messageId'], uuid=sender,
        messageName='ANSWER_TO_USER', payload=dict(pronounceText=text,
        pronounceTextType='application/text', items=[{'bubble':{'text':text}}],
        auto_listening=listen, finished=not listen))
    return web.json_response(body, headers={'Cache-Control':'no-store'})


class Skill:
    def __init__(self, path, owner='', ask=ask_bridge, candidate=None, wait=WAIT):
        self.path, self.owner, self.ask, self.candidate = path, owner, ask, candidate
        self.wait = wait
        self.answers = {}
        self.jobs = {}
        self.sent = []

    async def compute(self, text):
        try:
            async with asyncio.timeout(90):
                value = await self.ask(text)
                return value if isinstance(value,str) and value.strip() else RETRY
        except Exception:
            return RETRY

    def expire(self):
        now = time.monotonic()
        self.sent = [t for t in self.sent if now-t < 60]
        for cache in [self.answers, self.jobs]:
            for key, (t, _) in list(cache.items()):
                if now-t > 180:
                    del cache[key]

    async def handle(self, request):
        # Refuse plaintext forwarding from a tunnel that also offers HTTP.
        # Local test calls without a proxy header remain available.
        forwarded = request.headers.getall('X-Forwarded-Proto', [])
        if forwarded and forwarded != ['https']:
            raise web.HTTPForbidden()
        if not hmac.compare_digest(request.path.encode(), self.path.encode()):
            raise web.HTTPNotFound()
        try:
            data = await request.json()
            owner, device, text = parse(data)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise web.HTTPBadRequest() from None
        if self.owner and not hmac.compare_digest(owner,self.owner):
            raise web.HTTPForbidden()
        if data['messageName'] == 'CLOSE_APP':
            return web.Response(status=204)
        if not self.owner:
            if self.candidate:
                private_file(self.candidate, owner)
            return reply(data, READY)
        self.expire()
        key = (device, data['sessionId'], data['messageId'])
        if key in self.answers:
            return reply(data,*self.answers[key][1])
        command = text.lower().strip(' .?!')
        if command in {'хватит','выход','выйти','стоп','отмена'}:
            job = self.jobs.pop(device,None)
            if job:
                job[1].cancel()
            return reply(data,'До встречи.')
        if command == 'проверка связи':
            return reply(data, READY)
        if command in POLL and device in self.jobs:
            task = self.jobs[device][1]
        elif (data['messageName']=='RUN_APP' or data['payload'].get('new_session')
              or not text or command in {'/start','start'}):
            if device in self.jobs:
                return reply(data,'Есть предыдущий запрос. Скажите «Ответ», чтобы его услышать.',True)
            return reply(data,PROMPT,True)
        elif command in POLL:
            return reply(data,'Ожидающих ответов нет. Задайте вопрос.',True)
        elif device in self.jobs:
            return reply(data,'Уже есть вопрос. Скажите «Ответ» или «Отмена».',True)
        elif len(self.sent)>=6 or any(not task.done() for _,task in self.jobs.values()):
            return reply(data,'Bridge занят. Попробуйте чуть позже.')
        else:
            self.sent.append(time.monotonic())
            task = asyncio.create_task(self.compute(text))
            self.jobs[device] = (time.monotonic(),task)
        self.answers[key] = (time.monotonic(),(MORE,True))
        done,_ = await asyncio.wait({task},timeout=self.wait)
        if task.cancelled():
            return reply(data,'Запрос отменён.')
        if done and self.jobs.get(device,(None,None))[1] is task:
            del self.jobs[device]
            self.answers[key] = (time.monotonic(),(task.result(),False))
        return reply(data,*self.answers[key][1])

    async def cleanup(self, app):
        tasks = [task for _,task in self.jobs.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)

    def app(self):
        app = web.Application(client_max_size=128*1024)
        app.router.add_post('/salute/{key}',self.handle)
        app.on_cleanup.append(self.cleanup)
        return app


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--enable', action='store_true',help='Use the last locally verified test sender')
    parser.add_argument('--model',default='')
    parser.add_argument('--wait',type=float,default=WAIT,help='Сколько секунд ждать GPT перед предложением сказать «Ответ»')
    args = parser.parse_args()
    if not 0 < args.wait <= WAIT:
        parser.error('Укажите время ожидания больше 0 и до 4,5 секунд включительно.')
    candidate = LOCAL/'salute-candidate'
    owner = ''
    if args.enable:
        if not candidate.is_file() or time.time()-candidate.stat().st_mtime>600:
            parser.error('Сначала проверьте связь из своего черновика в течение 10 минут.')
        owner = candidate.read_text().strip()
        if len(owner)!=64:
            parser.error('Повторите проверку связи.')
    options = panel_options() if args.enable else {}
    skill = Skill(secret_path(), owner, lambda text:ask_bridge(text,args.model,options=options), candidate, wait=args.wait)
    print('ChatGPT включён' if owner else 'Проверка связи без обращения к GPT',flush=True)
    web.run_app(skill.app(),host='127.0.0.1',port=PORT,access_log=None,print=None)
