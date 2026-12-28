"""Loopback-only test console for SberBoom speakers. Optional local pairing via macOS Keychain."""
import asyncio
import contextlib
import io
import logging
import hashlib
import time
import os
import sys
from dataclasses import replace
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from aiohttp import web
from speakers import with_cache, Speaker, private_address, responds
from receiver import packets, receive, encode_blocks, pcm_blocks, LOCAL, AIRPLAY_FRAME_MS
from receiver import spotify, spotify_binary, SpotifyKeyError
from cast_quality import AirPlaySession
from automation import Automation
from auto_inputs import AutoInputs, SETTINGS, audible, burst
from airplay_volume import AirPlayVolume
from lan_remote import Remotes, RemoteError
from sound import Room, Mix, BANDS, Equalizer, MusicFile, read_rooms, save_rooms
from answers import answer, AnswerError
from chatgpt_plan import ChatGPTPlan, safe_message
from tv_audio import TV, TVError, route_burst, notes
from native_login import WindowError, authorize
from saved_login import SavedLogin
from aiosber.audio.stream import AudioStream, AudioSourceError
from aiosber.auth.oauth import exchange_code_for_tokens, refresh_sberid_tokens
from aiosber.auth.pkce import PkceParams, build_authorize_url, extract_code_from_redirect
from aiosber.auth.sberid_bearer import SberIdBearerAuth
from aiosber.const import DEFAULT_PARTNER_NAME
from aiosber.exceptions import AuthError, PkceError, InvalidGrant
from aiosber.sbercast import SberCastBackend, SberCastSession, CastCertificateError
from aiosber.transport import HttpTransport, SslContextProvider

HOST = '127.0.0.1:5182'
URL = 'http://' + HOST
LIMIT = 32 * 1024 * 1024
DIRECT_AUDIO = {'test', 'file', 'air1', 'air2', 'spotify', 'speak'}
SOURCES = {'air1':'AirPlay 1', 'air2':'AirPlay 2', 'file':'Файл', 'spotify':'Spotify Connect',
           'test':'Сигнал', 'speak':'Озвучка', 'hybrid1':'AirPlay 1 · ТВ', 'hybrid2':'AirPlay 2 · ТВ',
           'tvtest':'Тест ТВ', 'castAir':'AirPlay 1', 'castSpotify':'Spotify Connect',
           'castFile':'Файл', 'castTest':'Сигнал'}
TV_ACTIONS = {'tvprobe', 'tvtest', 'hybrid1', 'hybrid2'}
TV_ADDRESS = LOCAL / 'tv-address'


def explain(error):
    if isinstance(error, (WindowError, TVError, SpotifyKeyError)):
        return str(error)
    if isinstance(error, PkceError):
        return 'Нужна полная ссылка из текущего входа. Откройте Сбер ID ещё раз.'
    if isinstance(error, CastCertificateError):
        return 'Сертификат колонки не совпал. Передача остановлена.'
    if isinstance(error, AuthError):
        return 'Сбер отклонил авторизацию. Войдите заново.'
    if isinstance(error, AudioSourceError):
        return 'Ошибка обработки аудио. Проверьте формат файла.'
    if isinstance(error, LookupError):
        return 'Этой колонки нет среди доступных в Сбер ID. Проверьте аккаунт и обновите список.'
    status = getattr(error, 'status_code', None)
    if isinstance(status, int):
        return f'Сервис Сбера вернул HTTP {status}. Повторите позже.'
    return f'Ошибка на этапе подключения или передачи ({type(error).__name__}).'


class Bridge:
    def __init__(self, inputs_path=None, *, retry_missing=False, vault=None, login_host=HOST):
        self.vault = vault
        self.restore_enabled = False
        self.login_retry = 0
        self.retry_missing = retry_missing
        self.speakers = {}
        self.cached = set()
        self.source = 'sberhome-audio_' + str(uuid.uuid4())
        self.backend = self.http = self.task = self.pkce = None
        self.login_store = SavedLogin(vault)
        self.lock = asyncio.Lock()
        self.status = 'Поиск колонок в локальной сети…'
        self.frames = 0
        self.stream_rate = None
        self.stream_latency = None
        self.stage = ''

        self.account = {}
        self.found = {}
        self.reachable = set()
        self.rooms = read_rooms()
        self.seen = {}
        self.checked = {}
        self.scanned = 0
        self.scan_lock = asyncio.Lock()
        self.monitor = None
        self.active = self.action = ''
        self.ha = Automation()
        self.remotes = Remotes(vault)
        self.inputs = AutoInputs(self, inputs_path)
        self.air_volume = AirPlayVolume(inputs_path.with_name('volume-restore.json') if inputs_path else None)
        self.senders = {}
        self.ask_lock = asyncio.Lock()
        self.chatgpt = ChatGPTPlan(LOCAL / 'chatgpt-clients.json', login_host, vault=vault)
        self.speech_session = uuid.uuid4().hex

    @staticmethod
    def key(speaker):
        return hashlib.sha256(speaker.identity.encode()).hexdigest()[:16]

    def room(self, key):
        return self.rooms.setdefault(key, Room())

    def configure(self, key, data):
        room = self.room(key)
        new = Room(**{**room.settings(), **data})
        save_rooms({**self.rooms, key:new})
        room.label, room.mix = new.label, new.mix
        room.air_bitrate = new.air_bitrate
        room.air_latency = new.air_latency
        room.auto_remote = new.auto_remote
        if data.get('autoRemote') is True and self.vault:
            self.remotes.paused.discard(key)

    def merge(self):
        current = {**self.account, **self.found}
        # Prefer an address verified this session over a stale Bonjour cache entry.
        for key, speaker in self.account.items():
            if speaker.ip and self.found.get(key) in self.cached:
                current[key] = speaker
        self.speakers = current

    async def scan(self, extra_ip=None):
        async with self.scan_lock:
            hints = [s.ip for s in self.account.values() if s.ip]
            if extra_ip:
                hints.append(extra_ip)
            fresh, cached = await with_cache(hints=hints, retry_missing=self.retry_missing)
            available = await asyncio.gather(*(responds(s) for s in cached))
            self.reachable = {self.key(s) for s, ok in zip(cached, available) if ok}
            self.scanned = int(time.time())
            self.cached = set(cached)
            self.found = {self.key(s): s for s in sorted(cached + fresh,
                          key=lambda s: (s.name.casefold(), s.identity))}
            self.merge()
            for k, s in self.speakers.items():
                if self.checked.get(k) and self.checked[k][0] != s.ip:
                    self.checked.pop(k, None)
            for item in fresh:
                self.seen[self.key(item)] = self.scanned
            if self.status in ('Готов к работе.', 'Колонки пока не найдены.') or self.status.startswith('Поиск колонок'):
                self.status = 'Готов к работе.' if self.speakers else 'Колонки пока не найдены.'

            if self.restore_enabled:
                self.resume_saved()

    def resume_saved(self):
        """Only the process holding the Bridge socket may rotate keys or reconnect."""
        if not self.vault or self.lock.locked():
            return
        if (not self.backend and not self.pkce and (not self.task or self.task.done())
                and time.monotonic() >= self.login_retry and self.vault.has('sber-id')):
            self.login_retry = time.monotonic() + 120
            self.task = asyncio.create_task(self.restore_login())
        for key, speaker in self.found.items():
            if (speaker not in self.cached and key not in self.remotes.paused
                    and self.room(key).auto_remote and self.vault.has(key) and not self.remotes.running(key)):
                self.remotes.resume(key, speaker)

    async def watch(self):
        while True:
            await asyncio.sleep(25)
            if not self.scan_lock.locked():
                try:
                    await self.scan()
                except (OSError, TimeoutError):
                    self.cached = set(self.speakers.values())

    def devices(self):
        result = {}
        busy = self.task and not self.task.done()
        for key, speaker in self.speakers.items():
            active = busy and key == self.active and not self.action.startswith('box')
            streaming = active and self.frames > 0
            seen = key in self.found and self.found[key] not in self.cached
            result[key] = dict(name=speaker.name, firmware=speaker.firmware,
                inputs=self.inputs.snapshot(key),
                airSender=self.senders[key].id if key in self.senders and
                          (not active or self.action in ('air2','hybrid2')) else '',
                volumeBeforeAirPlay=self.air_volume.saved.get(key),
                streamBitrate=self.stream_rate if active else None,
                streamLatency=self.stream_latency if active else None,
                volumeNotice=self.air_volume.notes.get(key,'') if active or key in self.air_volume.saved else '',
                remote=self.remotes.snapshot(key),
                seen=seen, discovery=speaker.via if seen else None,
                reachable=key in self.reachable and speaker in self.cached,
                address=bool(speaker.ip), account=key in self.account, lastSeen=self.seen.get(key),
                verified=self.checked.get(key, (None,None))[1], source=SOURCES.get(self.action,'') if active else '',
                activity='Передача' if streaming else 'Ожидание' if active else 'Свободен',
                frames=self.frames if active else 0, **self.room(key).settings())
        return result

    async def native_login(self, remember=False):
        self.pkce = PkceParams.generate()
        try:
            redirect = await authorize(self.pkce)
            self.status = 'Сверяю доступ к колонкам…'
            await self.login(redirect, remember)
        except Exception as error:
            self.status = explain(error)
        finally:
            self.pkce = None

    async def login(self, value, remember=False):
        uri = urlsplit(value)
        if not self.pkce or (uri.scheme, uri.netloc) != ('companionapp', 'host'):
            raise PkceError('URL')
        code = extract_code_from_redirect(value, expected_state=self.pkce.state)
        params, self.pkce = self.pkce, None
        await self.open_account(lambda http: exchange_code_for_tokens(http, code, params.verifier))
        if remember:
            await self.login_store.save()

    async def restore_login(self):
        store = self.login_store
        if not await store.load():
            return
        self.status = 'Восстанавливаю вход в Сбер ID…'

        async def renew(http):
            tokens = await refresh_sberid_tokens(http, store.token)
            if not tokens.refresh_token:
                tokens.refresh_token = store.token
            # Rotation can invalidate the previous key even if device discovery fails.
            await store.refreshed(tokens)
            return tokens

        try:
            await self.open_account(renew)
            self.status = 'Вход в Сбер ID восстановлен.'
        except InvalidGrant:
            await store.forget()
            self.status = 'Срок сохранённого входа истёк. Войдите в Сбер ID заново.'
        except Exception:
            self.status = 'Не удалось восстановить вход в Сбер ID. Повторите попытку в меню аккаунта.'
        finally:
            if not self.backend:
                store.token = None

    async def open_account(self, obtain):
        context = await SslContextProvider().get()
        http = httpx.AsyncClient(verify=context, trust_env=False, timeout=16)
        try:
            tokens = await obtain(http)
            self.login_store.token = tokens.refresh_token
            auth = SberIdBearerAuth(http, tokens, on_refreshed=self.login_store.refreshed)
            transport = HttpTransport(http=http, auth=auth,
                                      base_url='https://staros-api-md.devices.sberbank.ru',
                                      auth_header_name='Authorization', auth_header_prefix='Bearer ')
            backend = SberCastBackend(transport, self.source)
            try:
                devices = await backend.async_devices()
            except BaseException:
                await backend.async_close()
                raise
        except BaseException:
            self.login_store.token = None
            await http.aclose()
            raise
        self.backend, self.http = backend, http
        self.inputs.paused = False
        for device in devices:
            if device.product != 'sberboom':
                continue
            speaker = Speaker('SberBoom ' + str(len(self.account) + 1), '?', device.canonical_id, '')
            self.account[self.key(speaker)] = speaker
            self.remotes.account_pins[self.key(speaker)] = device.fingerprint
        self.merge()
        self.status = 'Вход выполнен. Можно проверить соединение без звука.'

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None
        self.frames = 0
        self.active = self.action = ''
        self.status = 'Остановлено.'

    async def close(self):
        self.speech_session = uuid.uuid4().hex
        self.inputs.paused = True
        await self.stop()
        await self.inputs.close()
        await self.ha.stop()
        await self.remotes.close()
        self.checked.clear()
        self.account.clear()
        self.merge()
        if self.backend:
            await self.backend.async_close()
        if self.http:
            await self.http.aclose()
        self.http = self.backend = self.pkce = None
        self.login_store.token = None
        self.status = 'Сеанс завершён. Данные входа удалены из памяти приложения.'

    async def session(self, speaker, bitrate=64, latency='stable'):
        if not speaker.ip:
            raise WindowError('Адрес колонки неизвестен. Укажите его в настройках комнаты.')
        self.stage = 'Проверка доступа Сбер ID'
        devices = await self.backend.async_devices()
        device = next((d for d in devices if d.canonical_id == speaker.identity
                       and d.product == 'sberboom'), None)
        if device is None:
            raise LookupError()
        options = {}
        if self.action.startswith('cast'):
            from cast_quality import StartupClock, TIMINGS
            from sberbox_clock import speaker_endpoint
            options['clock'] = StartupClock(endpoint_factory=speaker_endpoint(speaker.ip),
                probe_interval=TIMINGS[latency].probe_ms / 1000)
        remote = self.remotes.items.get(self.key(speaker))
        if remote and remote.running:
            if not remote.ready or remote.client.host != speaker.ip:
                raise WindowError('Пульт ещё подключается или адрес колонки изменился.')
            client = remote.client

            async def channel(host, context):
                # SberCastSession checks the channel's peer certificate against
                # the account fingerprint before transmitting any credentials.
                if not remote.ready or remote.client is not client or host != client.host:
                    raise ConnectionError('Remote connection changed')
                return client.open_raw_channel()

            options['ws_factory'] = channel
        if bitrate != 64 or latency != 'stable':
            return AirPlaySession(speaker.ip, device, self.source, bitrate=bitrate,
                                  latency=latency, **options)
        return SberCastSession(speaker.ip, device, self.source, **options)

    def progress(self, count):
        self.frames = count
        self.status = 'Аудиопакеты уходят на колонку.'

    def tv_progress(self, count):
        self.frames = count
        self.status = 'Передача через микшер ТВ. Выход выбирает сам телевизор.'

    def route_status(self, mode):
        self.frames = 0
        self.status = {'tv':'Подключаю аудиовыход ТВ…',
                       'speaker':'ТВ спит. Подключаю SberBoom…',
                       'pause':'Состояние ТВ не подтверждено. Прямая передача заблокирована.'}[mode]

    async def hybrid(self, action, speaker):
        self.stage = 'Связь с ТВ'
        tv = TV(TV_ADDRESS.read_text().strip())
        await tv.verify()
        if action == 'tvprobe':
            self.status = {'tv':'ТВ включён.', 'sleep':'ТВ спит.',
                           'unknown':'Не удалось определить состояние ТВ.'}[await tv.power()]
            return
        if action == 'tvtest':
            await tv.play(notes(),self.tv_progress)
            self.status = 'Android принял две ноты. Проверьте, остался ли слышен звук ТВ.'
            return
        async def direct(blocks):
            await self.play_airplay(speaker,blocks)
        version = int(action[-1])
        async with receive(version) as (reader, control), self.sender(self.key(speaker),control):
            while True:
                self.stage = 'ТВ и AirPlay'
                self.status = 'Выберите SberBoom Bridge в AirPlay. Жду музыку.'
                async with contextlib.aclosing(pcm_blocks(reader, version)) as blocks:
                    async for block in blocks:
                        if audible(block):
                            audio = Equalizer(self.room(self.key(speaker))).stream(burst(block,blocks))
                            await route_burst(tv, audio, direct, self.tv_progress, self.route_status)
                            break

    @contextlib.asynccontextmanager
    async def sender(self,key,control):
        if control:
            self.senders[key] = control
        try:
            yield
        finally:
            if control and self.senders.get(key) is control:
                self.senders.pop(key,None)

    async def play_airplay(self,speaker,blocks):
        # Snapshot once per burst. Changing the room preference must never
        # change encoder duration halfway through an open SberCast session.
        room = self.room(self.key(speaker))
        rate, latency = room.air_bitrate, room.air_latency
        self.stream_rate, self.stream_latency = rate, latency
        try:
            await self.play(speaker,encode_blocks(blocks,rate),bitrate=rate,latency=latency)
        finally:
            self.stream_rate = self.stream_latency = None

    async def play(self, speaker, stream, *, bitrate=64, latency='stable'):
        async with contextlib.aclosing(stream):
            first = await anext(stream)
            async def ready():
                yield first
                async for packet in stream:
                    yield packet
            session = await self.session(speaker,bitrate=bitrate,latency=latency)
            self.stage = 'Синхронизация и отправка аудио'
            self.frames = 0
            try:
                key = self.key(speaker)
                if self.action in ('air1','air2','hybrid1','hybrid2') and self.inputs.enabled(key,'airFull'):
                    async with self.air_volume.playback(key,self.remotes.items.get(key),self.progress) as progress:
                        await session.async_play(ready(), on_progress=progress)
                else:
                    await session.async_play(ready(), on_progress=self.progress)
            finally:
                await session.async_close()
        self.status = 'Передача завершена. Проверьте, был ли слышен звук.'

    async def cast_input(self, key, speaker, stream):
        try:
            async with contextlib.aclosing(stream):
                blocks = Equalizer(self.room(key)).stream(stream)
                if self.action == 'air2':
                    await self.play_airplay(speaker,blocks)
                else:
                    await self.play(speaker,encode_blocks(blocks))
            self.status = 'Передача завершена. Жду музыку.'
        except Exception as error:
            self.status = explain(error)
            raise

    async def run(self, action, speaker, data):
        self.frames = 0
        self.status = 'Проверяю соединение с колонкой…'
        try:
            if action in TV_ACTIONS:
                await self.hybrid(action, speaker)
                return
            key = self.key(speaker)
            room = self.room(key)
            session = await self.session(speaker)
            self.stage = 'Подключение SberCast'
            try:
                if action == 'speak':
                    self.stage = 'Озвучка'
                    await session.async_speak(data)
                    self.status = 'Колонка приняла текст для озвучки.'
                    return
                self.checked.pop(key, None)
                await session.async_probe()
                self.checked[key] = (speaker.ip, int(time.time()))
            finally:
                await session.async_close()
            self.status = 'SberCast подключён. Сертификат колонки проверен.'
            if action == 'probe':
                return
            if action in ('test', 'file'):
                self.stage = 'Декодирование'
                source = AudioStream.test_tone() if action == 'test' else MusicFile(io.BytesIO(data), room)
                async with source:
                    async def frames():
                        async for f in source:
                            yield f
                    await self.play(speaker, frames())
                return
            self.stage = 'Запуск приёмника ' + SOURCES[action]
            version = 1 if action == 'spotify' else int(action[-1])
            receiver = spotify() if action == 'spotify' else receive(version)
            async with receiver as (reader,control), self.sender(key,control):
                while True:
                    self.frames = 0
                    self.stage = 'Приём ' + SOURCES[action]
                    self.status = f'Выберите SberBoom Bridge в {SOURCES[action]} и включите музыку.'
                    async with contextlib.aclosing(pcm_blocks(reader, version)) as blocks:
                        if action == 'spotify':
                            await self.play(speaker, encode_blocks(Equalizer(room).stream(blocks)))
                            continue
                        async for block in blocks:
                            if audible(block):
                                await self.play_airplay(speaker,Equalizer(room).stream(burst(block,blocks)))
                                break
        except Exception as error:
            self.status = self.stage + '. ' + explain(error)

    def state(self):
        return dict(speakers={k: f'{s.name} · {s.firmware}' + (' · из памяти' if s in self.cached else '') for k, s in self.speakers.items()},
                    signed=bool(self.backend), busy=bool(self.task and not self.task.done()),
                    continuousRemote=True, airVolumeSupported=True, airFrameMs=AIRPLAY_FRAME_MS,
                    loginSaved=self.login_store.saved, loginWarning=self.login_store.warning,
                    status=self.status, frames=self.frames,
                    tvConfigured=TV_ADDRESS.is_file(), devices=self.devices(), bands=BANDS,
                    active=self.active if self.task and not self.task.done() else '',
                    scanned=self.scanned, scanning=self.scan_lock.locked(),
                    spotify=bool(spotify_binary()), openai=bool(os.getenv('OPENAI_API_KEY')),
                    mqtt=self.ha.status, mqttEnabled=bool(self.ha.task), control=self.ha.control)


def application(bridge, restart_event=None, *, sberbox=False, host=HOST, https_host=None):
    instance = uuid.uuid4().hex
    plan = bridge.chatgpt
    voice = None
    if sberbox:
        from android.voice import VoicePanel
        from android import box_audio
        voice = VoicePanel(bridge)
        auto_air = box_audio.AutoAir(bridge)

    def restarting():
        return restart_event is not None and restart_event.is_set()

    def can_restart():
        return (restart_event is not None and not restarting() and not (voice and voice.running)
                and not bridge.lock.locked() and not bridge.ask_lock.locked() and not plan.lock.locked()
                and (bridge.task is None or bridge.task.done())
                and not any(r.phase in ('connecting', 'pairing', 'reading')
                            for r in bridge.remotes.items.values()))

    @web.middleware
    async def local(request, handler):
        expected = https_host if request.secure else host
        if not expected or request.host != expected or (request.method == 'POST' and
            (request.headers.get('Origin') != request.scheme + '://' + expected or request.headers.get('X-Bridge') != 'local')):
            raise web.HTTPForbidden()
        if request.method == 'POST' and restarting():
            raise web.HTTPConflict()
        resp = await handler(request)
        resp.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        return resp

    app = web.Application(middlewares=[local], client_max_size=LIMIT + 1)
    async def asset(request):
        name = 'index.html' if request.path == '/' else request.path[1:]
        return web.Response(body=Path(__file__).with_name(name).read_bytes(),
                            content_type={'index.html':'text/html','panel.js':'text/javascript',
                                          'panel.css':'text/css','boom.svg':'image/svg+xml'}[name],
                            charset='utf-8')

    def snapshot():
        result = dict(bridge.state(), instance=instance, canRestart=can_restart(), sberbox=sberbox,
                      speechSession=bridge.speech_session)
        if sberbox:
            result.update(boxPlaying=bool(result['active'] and bridge.action.startswith('box')),
                          boxAudio=dict(box_audio.support(), auto=auto_air.key, note=auto_air.note,
                                        autoCast=auto_air.cast, cast=True,
                                        casting=bool(result['active'] and bridge.action.startswith('cast'))),
                          voiceTrial=voice.status(),
                          boxStorage=bool(bridge.vault), tvConfigured=False,
                          airVolumeSupported=False, spotify=False)
        return result

    async def state(request):
        return web.json_response(snapshot())

    async def payload(request):
        if not 0 < (request.content_length or 0) <= 16384:
            raise web.HTTPBadRequest()
        try:
            data = await request.json()
            if isinstance(data, dict):
                return data
        except (ValueError, TypeError):
            pass
        raise web.HTTPBadRequest()

    async def restart(request):
        data = await payload(request)
        if data.get('confirmed') is not True or data.get('instance') != instance:
            raise web.HTTPPreconditionFailed(text='Обновите панель и подтвердите перезапуск заново.')
        if not can_restart():
            raise web.HTTPConflict()
        restart_event.set()
        return web.json_response({'restarting': True}, status=202)

    async def trial(request):
        data = await payload(request)
        if restarting():
            raise web.HTTPConflict()
        return await voice.handle(data, request.headers.get('X-Speaker'))

    async def chatgpt(request):
        data = await payload(request)
        action = data.get('action')
        if plan.lock.locked():
            raise web.HTTPConflict()
        async with plan.lock:
            try:
                if action == 'begin':
                    if sberbox and request.secure:
                        raise web.HTTPBadRequest(text='Откройте локальную панель SberBox через ADB на Mac для входа в ChatGPT.')
                    return web.json_response({'url': plan.begin(data.get('client', ''), remember=data.get('remember') is True)})
                if action == 'logout':
                    if voice:
                        await voice.close()
                    await plan.logout()
                elif action in ('remember', 'forget'):
                    await plan.remember(action == 'remember')
                elif action == 'cancel':
                    plan.pending = None
                elif action != 'status':
                    raise web.HTTPBadRequest()
                return web.json_response(plan.info())
            except web.HTTPException:
                raise
            except Exception as exc:
                raise web.HTTPBadRequest(text=safe_message(exc)) from None

    async def callback(request):
        if sberbox and request.secure:
            raise web.HTTPNotFound()
        if request.method != 'GET' or restarting() or plan.lock.locked():
            raise web.HTTPConflict()
        async with plan.lock:
            try:
                await plan.finish(request.query)
                message = ('ChatGPT подключён. ' + (plan.notice or ('Вход сохранён на SberBox.' if plan.saved else ''))
                           + ' Закройте вкладку и вернитесь в SberBoom Bridge.')
            except Exception as exc:
                message = safe_message(exc)
                if plan.pending is None:
                    plan.notice = message
        return web.Response(text=message, headers={'X-Content-Type-Options':'nosniff'})

    async def ask(request):
        if bridge.ask_lock.locked():
            raise web.HTTPConflict()
        async with bridge.ask_lock:
            try:
                data = await payload(request)
                if data.get('provider') == 'chatgpt':
                    if plan.lock.locked() or plan.pending:
                        raise web.HTTPConflict()
                    async with plan.lock:
                        try:
                            result = await plan.ask(data.get('question'), data.get('model'),
                                                    data.get('generation'))
                        except Exception as exc:
                            raise web.HTTPBadRequest(text=safe_message(exc)) from None
                else:
                    result = await answer(**data)
                return web.json_response({'answer':result})
            except AnswerError as error:
                raise web.HTTPBadRequest(text=str(error))
            except TypeError:
                raise web.HTTPBadRequest()

    async def remote(request):
        key = request.headers.get('X-Speaker')
        data = await payload(request)
        if key not in bridge.speakers:
            raise web.HTTPBadRequest(text='Выберите комнату.')
        if bridge.lock.locked() or restarting():
            raise web.HTTPConflict()
        # Pairing itself is a background task. The foreground lock protects
        # only setup and short commands against a concurrent logout or cast.
        async with bridge.lock:
            speaker = bridge.speakers.get(key)
            if speaker is None:
                raise web.HTTPBadRequest(text='Комната больше не доступна.')
            if sberbox:
                if data.get('action') == 'airCommand':
                    raise web.HTTPBadRequest(text='Управляйте треками AirPlay 1 на отправителе.')
                if not bridge.vault:
                    if data.get('action') in ('save', 'restore'):
                        raise web.HTTPBadRequest(text='Сохранение отключено.')
                    data['remember'] = False
                elif data.get('action') == 'pair':
                    data['remember'] = True
            if data.get('action')=='airCommand':
                sender=bridge.senders.get(key)
                if (not sender or not bridge.devices()[key]['airSender']
                        or not await sender.send(data.get('command'),data.get('sender'))):
                    raise web.HTTPBadRequest(text='Отправитель AirPlay не подтвердил команду. Проверьте плеер на устройстве.')
                return web.json_response({'state':snapshot()})
            try:
                result = await bridge.remotes.handle(
                    key, speaker, data,
                    busy=bool(bridge.task and not bridge.task.done() and bridge.active == key),
                    fresh=key in bridge.found and speaker not in bridge.cached,
                    memory_only=sberbox and not bridge.vault)
                if data.get('action') in ('disconnect','forget') and bridge.inputs.enabled(key,'remote'):
                    bridge.inputs.configure(key,'remote',False)
                elif (bridge.inputs.path and data.get('action') in ('pair','restore','connect','save')
                      and data.get('remember') is True and not bridge.inputs.enabled(key,'remote')):
                    bridge.inputs.configure(key,'remote',True)
            except RemoteError as error:
                raise web.HTTPBadRequest(text=str(error))
        return web.json_response({'state':snapshot(), **(result or {})})

    async def action(request):
        which = request.match_info['name']
        destination = request.headers.get('X-Output', 'box')
        cast = destination == 'speaker'
        if sberbox and which.startswith('box') and destination not in ('box','speaker'):
            raise web.HTTPBadRequest(text='Выберите выход звука.')
        if bridge.lock.locked():
            raise web.HTTPConflict()
        async with bridge.lock:
            try:
                if which == 'stop':
                    await bridge.stop()
                elif which == 'logout':
                    if voice:
                        await voice.close()
                    if bridge.vault:
                        bridge.remotes.paused.update(bridge.remotes.items)
                    await bridge.close()
                    if bridge.vault or bridge.login_store.saved or bridge.login_store.warning:
                        await bridge.login_store.forget()
                    if bridge.inputs.path:
                        bridge.inputs.monitor = asyncio.create_task(bridge.inputs.watch())
                elif which == 'input':
                    key = request.headers.get('X-Speaker')
                    data = await payload(request)
                    kind = data.get('kind')
                    if key not in bridge.speakers or data.get('confirmed') is not True:
                        raise web.HTTPPreconditionRequired(text='Подтвердите настройку для комнаты.')
                    if bridge.inputs.casting == (key,kind):
                        raise web.HTTPConflict()
                    try:
                        bridge.inputs.configure(key,kind,data.get('enabled'))
                    except (ValueError,OSError):
                        raise web.HTTPBadRequest(text='Не удалось сохранить настройку приёмника.')
                elif which == 'mix':
                    key = request.headers.get('X-Speaker')
                    if key not in bridge.speakers:
                        raise web.HTTPBadRequest()
                    try:
                        settings = await payload(request)
                        bridge.configure(key, settings)
                        if settings.get('autoRemote') is True and bridge.restore_enabled:
                            asyncio.get_running_loop().call_soon(bridge.resume_saved)
                    except (ValueError, TypeError):
                        raise web.HTTPBadRequest(text='Проверьте параметры комнаты.')
                elif which == 'mqtt':
                    try:
                        await bridge.ha.connect(bridge, **await payload(request))
                    except (ValueError, TypeError):
                        raise web.HTTPBadRequest(text='Проверьте адрес и порт MQTT.')
                elif which == 'unmqtt':
                    await bridge.ha.stop()
                elif sberbox and which == 'boxAuto':
                    key = request.headers.get('X-Speaker')
                    data = await payload(request)
                    enable = data.get('enabled')
                    if (type(enable) is not bool or data.get('confirmed') is not True
                            or request.headers.get('X-Direct-Audio') != 'once'):
                        raise web.HTTPPreconditionRequired(text='Подтвердите автоприём AirPlay.')
                    if enable:
                        caps = box_audio.support()
                        if cast and (not bridge.backend or key not in bridge.account):
                            raise web.HTTPBadRequest(text='Войдите в Сбер ID и выберите свою колонку.')
                        if key not in bridge.speakers or (not cast and not caps['output']) or not caps['air1']:
                            raise web.HTTPBadRequest(text='Профиль или приёмник недоступен.')
                        if bridge.task and not bridge.task.done():
                            raise web.HTTPConflict()
                    elif key != auto_air.key:
                        raise web.HTTPConflict()
                    await auto_air.configure(key, enable, cast)
                elif bridge.task and not bridge.task.done():
                    raise web.HTTPConflict()
                elif sberbox and which in ('boxAir','boxSpotify','boxFile','boxTest'):
                    if request.headers.get('X-Direct-Audio') != 'once':
                        raise web.HTTPPreconditionRequired(text='Подтвердите аудиовыход SberBox.')
                    caps = box_audio.support()
                    if which=='boxAir' and auto_air.key:
                        raise web.HTTPConflict()
                    if ((not cast and not caps['output']) or (which=='boxAir' and not caps['air1'])
                            or (which=='boxSpotify' and not caps['spotify'])):
                        raise web.HTTPBadRequest(text='Плеер или приёмник SberBox недоступен.')
                    key = request.headers.get('X-Speaker')
                    if key not in bridge.speakers:
                        raise web.HTTPBadRequest(text='Выберите профиль комнаты.')
                    if cast and (not bridge.backend or key not in bridge.account):
                        raise web.HTTPBadRequest(text='Войдите в Сбер ID и выберите свою колонку.')
                    data = None
                    if which == 'boxFile':
                        if not 0 < (request.content_length or 0) <= LIMIT:
                            raise web.HTTPBadRequest(text='Выберите аудиофайл до 32 МБ.')
                        data = await request.read()
                    bridge.active, bridge.frames = key, 0
                    bridge.action = which.replace('box','cast') if cast else which
                    bridge.status = 'Запускаю передачу на SberBoom…' if cast else 'Запускаю аудиовыход SberBox…'
                    bridge.task = asyncio.create_task(box_audio.run(bridge, which, key, data, cast))
                elif which == 'remember' and bridge.backend:
                    await bridge.login_store.save()
                elif which == 'forgetLogin':
                    await bridge.login_store.forget()
                elif which == 'restoreLogin' and not bridge.backend:
                    bridge.task = asyncio.create_task(bridge.restore_login())
                elif which in ('native','begin','login') and bridge.login_store.saved:
                    raise web.HTTPPreconditionFailed(text='Сначала удалите предыдущий сохранённый вход.')
                elif which == 'address' and bridge.backend:
                    key = request.headers.get('X-Speaker')
                    if key not in bridge.account:
                        raise web.HTTPBadRequest()
                    try:
                        ip = private_address((await payload(request))['address'])
                    except (KeyError, ValueError, TypeError):
                        raise web.HTTPBadRequest(text='Нужен локальный IPv4-адрес колонки.')
                    candidate = replace(bridge.speakers[key], ip=ip)
                    session = await bridge.session(candidate)
                    try:
                        await session.async_probe()
                    except Exception:
                        raise web.HTTPBadRequest(text='Проверка адреса и сертификата колонки не прошла.')
                    finally:
                        await session.async_close()
                    bridge.account[key] = candidate
                    bridge.checked[key] = (ip, int(time.time()))
                    bridge.merge()
                    bridge.status = 'Адрес проверен и сохранён до выхода из Сбер ID.'
                elif sberbox and which == 'discover':
                    try:
                        ip = private_address((await payload(request)).get('ip'))
                    except ValueError:
                        raise web.HTTPBadRequest(text='Нужен локальный IPv4-адрес колонки.')
                    await bridge.scan(ip)
                    if not any(s.ip == ip and s not in bridge.cached for s in bridge.found.values()):
                        raise web.HTTPBadRequest(text='Свежего ответа SberBoom нет. Проверьте адрес и повторите.')
                elif which == 'scan':
                    await bridge.scan()
                elif which == 'native' and not bridge.backend:
                    bridge.status = 'Завершите вход в отдельном окне Сбер ID на Mac.'
                    bridge.task = asyncio.create_task(bridge.native_login(request.headers.get('X-Remember') == 'yes'))
                elif which == 'begin' and not bridge.backend:
                    bridge.pkce = PkceParams.generate()
                    return web.json_response(dict(url=build_authorize_url(
                        bridge.pkce, partner_name=DEFAULT_PARTNER_NAME)))
                elif which == 'login' and not bridge.backend:
                    if not 0 < (request.content_length or 0) <= 8192:
                        raise web.HTTPBadRequest()
                    await bridge.login((await request.text()).strip(), request.headers.get('X-Remember') == 'yes')
                elif which in (DIRECT_AUDIO | TV_ACTIONS | {'probe'}) and bridge.backend:
                    if which in TV_ACTIONS and not TV_ADDRESS.is_file():
                        raise web.HTTPPreconditionRequired(text='Телевизор не настроен.')
                    if which in DIRECT_AUDIO and request.headers.get('X-Direct-Audio') != 'once':
                        raise web.HTTPPreconditionRequired(text='Подтвердите переключение источника.')
                    speaker = bridge.speakers.get(request.headers.get('X-Speaker'))
                    if not speaker:
                        raise web.HTTPBadRequest()
                    room_key = bridge.key(speaker)
                    if bridge.inputs.enabled(room_key,which):
                        raise web.HTTPPreconditionRequired(text='Приёмник уже включён в автоматическом режиме.')
                    if (bridge.remotes.running(room_key) and which != 'tvprobe'
                            and not bridge.remotes.items[room_key].ready):
                        raise web.HTTPPreconditionRequired(
                            text='Дождитесь подключения пульта этой комнаты.')
                    data = await request.read() if which == 'file' else None
                    if which == 'speak':
                        speech = await payload(request)
                        if 'speechSession' in speech and (
                                speech['speechSession'] != bridge.speech_session
                                or not plan.session or speech.get('generation') != plan.session.generation):
                            raise web.HTTPPreconditionFailed(text='Сеанс изменился. Ответ оставлен на экране.')
                        data = speech.get('text')
                        if not isinstance(data,str) or not 0 < len(data.strip()) <= 1000:
                            raise web.HTTPBadRequest(text='Озвучка принимает от 1 до 1000 символов.')
                    if which == 'spotify' and not spotify_binary():
                        raise web.HTTPPreconditionRequired(text='Установите librespot через Homebrew.')
                    bridge.active = bridge.key(speaker)
                    bridge.action = which
                    bridge.frames = 0
                    bridge.status = 'Подключение…'
                    bridge.task = asyncio.create_task(bridge.run(which, speaker, data))
                else:
                    raise web.HTTPBadRequest()
            except web.HTTPException:
                raise
            except Exception as e:
                bridge.status = explain(e)
        return await state(request)

    async def start(app):
        if sberbox:
            auto_air.start()
        await plan.restore()
        await bridge.scan()
        bridge.monitor = asyncio.create_task(bridge.watch())

    async def cleanup(app):
        bridge.monitor.cancel()
        await asyncio.gather(bridge.monitor, return_exceptions=True)
        if voice:
            await voice.close()
            await auto_air.close()
        await bridge.close()

    if voice:
        app.router.add_post('/voice-trial', trial)
    app.router.add_get('/', asset)
    app.router.add_get('/panel.js', asset)
    app.router.add_get('/panel.css', asset)
    app.router.add_get('/boom.svg', asset)
    app.router.add_post('/ask', ask)
    app.router.add_post('/chatgpt', chatgpt)
    app.router.add_get('/auth/callback', callback)
    app.router.add_post('/remote', remote)
    app.router.add_post('/restart', restart)
    app.router.add_get('/state', state)
    app.router.add_post('/do/{name}', action)
    app.on_startup.append(start)
    app.on_cleanup.append(cleanup)
    return app


async def serve(port):
    restart_event = asyncio.Event()
    bridge = Bridge(SETTINGS)
    runner = web.AppRunner(application(bridge, restart_event), handle_signals=True,
                           access_log=None, shutdown_timeout=4)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', port).start()
        # Only the process that owns the listening socket may rotate a saved token.
        bridge.task = asyncio.create_task(bridge.restore_login())
        bridge.inputs.monitor = asyncio.create_task(bridge.inputs.watch())
        print(f'Bridge запущен на {URL}', flush=True)
        await restart_event.wait()
    finally:
        await runner.cleanup()


def main(port=5182):
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(serve(port))
    except (web.GracefulExit, KeyboardInterrupt):
        return
    # Only an accepted restart reaches here, after the listener and sessions close.
    os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == '__main__':
    main()
