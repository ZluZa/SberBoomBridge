"""Loopback Sign in with ChatGPT. Optional device-local encrypted session storage."""
import asyncio
import base64
import hashlib
import json
import math
import os
import secrets
import tempfile
import time
import uuid
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
import jwt

from answers import AnswerError, PROMPT

ISSUER = 'https://auth.openai.com'
API = 'https://api.openai.com/v1'
TOKEN = ISSUER + '/api/accounts/oauth/token'
DIRECT = 'chatgpt.tokens.use.direct'
DYNAMIC = 'dynamic_agent_client'
SCOPES = 'openid profile email offline_access resource.invoke ' + DIRECT
RELOGIN = 'Сеанс ChatGPT истёк. Войдите заново.'
NETWORK = 'Нет связи с OpenAI. Проверьте подключение и доступность сервиса в вашем регионе.'


def check(response):
    if response.is_success:
        return
    message = {
        400: 'OpenAI отклонил запрос. Проверьте доступ к подписке и повторите вход.',
        401: RELOGIN,
        403: 'OpenAI отказал в доступе. Проверьте регион и разрешение на использование подписки.',
        429: 'Достигнут лимит запросов ChatGPT. Повторите позже.',
    }.get(response.status_code, f'OpenAI вернул HTTP {response.status_code}. Попробуйте позже.')
    raise AnswerError(message)


async def read_answer(response):
    check(response)
    chunks = []
    async for line in response.aiter_lines():
        if not line.startswith('data:'):
            continue
        data = line[5:].strip()
        if data == '[DONE]':
            break
        event = json.loads(data)
        kind = event.get('type')
        if kind == 'response.output_text.delta':
            chunks.append(event['delta'])
        elif kind == 'response.completed':
            text = ''.join(chunks).strip()
            if text:
                return text[:1000]
            raise AnswerError('ChatGPT не вернул текст для озвучки.')
        elif kind in ('error', 'response.incomplete', 'response.failed'):
            detail = event.get('response', {}).get('error') or event.get('error') or event
            code = detail.get('code')
            if code == 'subscription_sharing_usage_limit_exceeded':
                raise AnswerError('Исчерпан лимит подписки для Bridge. Проверьте использование в ChatGPT.')
            if code == 'subscription_sharing_usage_unavailable':
                raise AnswerError('Использование подписки недоступно. Проверьте доступ Bridge в ChatGPT.')
            break
    raise AnswerError('Ответ ChatGPT прерван. Неполный текст не озвучен.')


@dataclass
class Session:
    client_id: str
    access: str
    refresh: str
    expires: float
    models: dict
    generation: str


class ChatGPTPlan:
    def __init__(self, path, host, transport=None, *, vault=None):
        self.vault = vault
        self.saved = False
        self.path = path
        self.redirect = f'http://{host}/auth/callback'
        self.transport = transport
        self.pending = self.session = None
        self.notice = ''
        self.lock = asyncio.Lock()
        self.reg = None

    async def restore(self):
        # Startup must work before Wi-Fi. Only refresh on demand, under plan.lock.
        if not self.vault:
            return
        try:
            raw = await self.vault.item('load', 'chatgpt')
            if raw is None:
                return
            record = json.loads(raw)
            reg = self._load()
            client = record['client']
            models = record['models']
            expiry = float(record['expires'])
            if (not all(isinstance(v, str) and v for v in
                        (client, record['access'], record['refresh'], record['identity']))
                    or reg['host'] != record['host'] or reg['clients'].get(client) != record['identity']
                    or not math.isfinite(expiry) or not isinstance(models, dict) or not models
                    or not all(isinstance(v, str) and v for v in models.values())):
                raise ValueError()
            self.session = Session(client, record['access'], record['refresh'],
                                   time.monotonic() + (expiry - time.time()), models,
                                   secrets.token_urlsafe(16))
            self.saved = True
        except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            self.notice = 'Не удалось прочитать сохранённый вход ChatGPT. Войдите заново.'

    async def remember(self, enabled):
        if not self.vault:
            raise AnswerError('Хранилище SberBox недоступно.')
        s = self.session
        if enabled and (not s or not s.refresh):
            raise AnswerError('Для сохранения входа нужен ключ обновления. Войдите в ChatGPT заново.')
        try:
            if enabled:
                reg = self._load()
                record = dict(host=reg['host'], client=s.client_id, identity=reg['clients'][s.client_id],
                              access=s.access, refresh=s.refresh, models=s.models,
                              expires=time.time() + (s.expires - time.monotonic()))
                await self.vault.item('save', 'chatgpt', json.dumps(record).encode())
            else:
                await self.vault.item('delete', 'chatgpt')
        except OSError:
            raise AnswerError('Не удалось изменить сохранённый вход ChatGPT на SberBox. Проверьте хранилище.') from None
        self.saved = enabled
        self.notice = ''

    async def _activate(self, session, remember):
        self.session = session
        self.notice = ''
        if not self.vault:
            return
        if remember:
            try:
                await self.remember(True)
                return
            except AnswerError as exc:
                warning = str(exc)
        else:
            warning = ''
        # A previous account or rotated refresh token must never be restored instead.
        await self.remember(False)
        self.notice = warning

    def _client(self):
        return httpx.AsyncClient(timeout=20, trust_env=False, transport=self.transport)

    def _save(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', dir=self.path.parent, delete=False) as fp:
            json.dump(self.reg, fp)
        os.replace(fp.name, self.path)

    def _load(self):
        if self.reg is None:
            if self.path.is_file():
                reg = json.loads(self.path.read_text())
                uuid.UUID(reg['host'])
                if not isinstance(reg['clients'], dict):
                    raise ValueError()
                self.reg = reg
            else:
                self.reg = {'host': uuid.uuid4().urn, 'clients': {}}
                self._save()
        return self.reg

    def info(self):
        if self.pending and self.pending['until'] <= time.monotonic():
            self.pending = None
            self.notice = 'Время входа истекло. Повторите вход.'
        s = self.session
        return dict(active=s.client_id if s else '', generation=s.generation if s else '',
                    accounts=list(self._load()['clients']), models=s.models if s else {},
                    pending=bool(self.pending), notice=self.notice, saved=self.saved,
                    storage=bool(self.vault), renewable=bool(s and s.refresh))

    def begin(self, client_id, *, remember=False):
        reg = self._load()
        if client_id and client_id not in reg['clients']:
            raise AnswerError('Выберите зарегистрированный аккаунт.')
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode()).digest()
        params = dict(client_id=client_id or DYNAMIC, response_type='code',
                      ext_agent_host_id=reg['host'], redirect_uri=self.redirect,
                      resource=API, scope=SCOPES, state=secrets.token_urlsafe(),
                      nonce=secrets.token_urlsafe(), code_challenge_method='S256',
                      code_challenge=base64.urlsafe_b64encode(digest).decode().rstrip('='))
        if not client_id:
            params['agent_name_hint'] = 'SberBoom Bridge'
        self.pending = dict(state=params['state'], nonce=params['nonce'], verifier=verifier,
                            client_id=client_id, remember=remember, until=time.monotonic()+300)
        self.notice = ''
        return ISSUER + '/api/accounts/authorize?' + urlencode(params)

    async def _identity(self, http, token, client_id, nonce):
        keys = await http.get(ISSUER + '/.well-known/jwks.json')
        check(keys)
        header = jwt.get_unverified_header(token)
        key = jwt.PyJWKSet.from_dict(keys.json())[header['kid']]
        claims = jwt.decode(token, key.key, algorithms=['RS256'], issuer=ISSUER,
                            audience=client_id, options={'require':['exp','sub','nonce']})
        if claims['nonce'] != nonce or not claims['sub'] or claims.get('azp', client_id) != client_id:
            raise ValueError()
        return hashlib.sha256(claims['sub'].encode()).hexdigest()

    @staticmethod
    def _tokens(data, old=None):
        if DIRECT not in data.get('scope', DIRECT if old else '').split():
            raise AnswerError('Разрешите Bridge использовать подписку при входе в ChatGPT.')
        if data.get('token_type','Bearer').lower() != 'bearer' or not data['access_token']:
            raise ValueError()
        return Session(data['client_id'] if not old else old.client_id, data['access_token'],
                       data.get('refresh_token') or (old.refresh if old else ''),
                       time.monotonic()+int(data['expires_in']), old.models if old else {},
                       old.generation if old else secrets.token_urlsafe(16))

    async def finish(self, query):
        pending = self.pending
        if not pending or pending['until'] <= time.monotonic() or query.get('state') != pending['state']:
            raise AnswerError('Ссылка устарела. Вернитесь в Bridge и повторите вход.')
        self.pending = None
        if 'error' in query:
            raise AnswerError('Вход отменён или отклонён. Проверьте доступ ChatGPT.')
        client_id = query.get('client_id', pending['client_id'])
        if (not client_id or client_id == DYNAMIC or not query.get('code')
                or pending['client_id'] and client_id != pending['client_id']):
            raise AnswerError('Регистрация ChatGPT не завершена. Повторите вход.')
        async with self._client() as http:
            response = await http.post(TOKEN, data=dict(grant_type='authorization_code',
                client_id=client_id, code=query['code'], code_verifier=pending['verifier'],
                redirect_uri=self.redirect, resource=API))
            check(response)
            data = response.json()
            identity = await self._identity(http, data['id_token'], client_id, pending['nonce'])
            clients = self.reg['clients']
            if clients.get(client_id, identity) != identity:
                raise AnswerError('Выполните вход с исходным аккаунтом или добавьте новый.')
            clients[client_id] = identity
            self._save()
            session = self._tokens(dict(data, client_id=client_id))
            response = await http.get(API + '/models', headers={'Authorization':'Bearer '+session.access})
            check(response)
            session.models = {m['slug']:m['display_name'] for m in response.json()['models']
                              if m.get('visibility') == 'list'}
            if not session.models:
                raise AnswerError('Нет доступных моделей ChatGPT для подписки.')
            await self._activate(session, pending['remember'])

    async def logout(self):
        if self.vault:
            await self.remember(False)
        s, self.session, self.pending = self.session, None, None
        self.notice = ''
        if not s or not s.refresh:
            return
        async with self._client() as http:
            for attempt in range(2):
                try:
                    r = await http.post(ISSUER + '/api/accounts/oauth/revoke', timeout=5,
                        data=dict(client_id=s.client_id, token=s.refresh, token_type_hint='refresh_token'))
                    if r.status_code == 200:
                        return
                    if r.status_code < 500:
                        break
                except httpx.HTTPError:
                    pass
                if not attempt:
                    await asyncio.sleep(.5)
        self.notice = 'Вход удалён локально. Отзыв доступа не подтверждён. Проверьте настройки ChatGPT.'

    async def _refresh(self, http, s):
        if not s.refresh:
            self.session = None
            raise AnswerError(RELOGIN)
        token = await http.post(TOKEN, data=dict(grant_type='refresh_token',
            client_id=s.client_id, refresh_token=s.refresh, resource=API))
        if token.status_code in (400, 401):
            try:
                error = token.json().get('error')
                code = error.get('code') if isinstance(error, dict) else error
            except (ValueError, AttributeError):
                code = None
            if code in ('invalid_grant', 'invalid_refresh_token', 'token_expired',
                        'refresh_token_expired', 'refresh_token_invalidated', 'refresh_token_reused'):
                if self.vault:
                    await self.remember(False)
                self.session = None
                self.notice = RELOGIN
                raise AnswerError(RELOGIN)
            raise AnswerError('Не удалось обновить вход ChatGPT. Повторите позже.')
        check(token)
        renewed = self._tokens(token.json(), s)
        if self.saved:
            await self._activate(renewed, True)
        else:
            self.session = renewed
        return renewed

    async def ask(self, question, model, generation):
        s = self.session
        if not s or generation != s.generation:
            raise AnswerError('Войдите в ChatGPT и повторите вопрос.')
        if not isinstance(question, str) or not 0 < len(question.strip()) <= 2000:
            raise AnswerError('Введите вопрос до 2000 символов.')
        if model not in s.models:
            raise AnswerError('Выберите модель своего аккаунта.')
        async with self._client() as http, asyncio.timeout(100):
            if s.expires <= time.monotonic()+60:
                s = await self._refresh(http, s)
            data = dict(model=model, input=[dict(role='user', content=question.strip())],
                        instructions=PROMPT, store=False, stream=True)
            async with http.stream('POST', API+'/responses', json=data, timeout=60,
                                   headers={'Authorization':'Bearer '+s.access}) as response:
                if response.status_code == 401 and s.refresh:
                    # Do not replay a question automatically or discard a renewable session.
                    s.expires = 0
                    raise AnswerError('ChatGPT отклонил запрос. Повторите вопрос для обновления входа.')
                if response.status_code == 401:
                    self.session = None
                return await read_answer(response)


def safe_message(exc):
    if isinstance(exc, AnswerError):
        return str(exc)
    if isinstance(exc, (httpx.HTTPError, TimeoutError)):
        return NETWORK
    return 'Не удалось проверить данные ChatGPT. Повторите вход.'
