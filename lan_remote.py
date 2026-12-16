"""One explicit local remote per room. No discovery, casting or automatic pairing here."""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field

import websockets
from mac_keychain import item
from speakers import private_address
from sboom_lan.api import SberSpeakerClient, PairTimeout
from sboom_lan.const import (DEFAULT_USER_AGENT, OP_GET_META_DATA, OP_GET_STATE,
                             ENVELOPE_FIELD_REQUEST_DATA)
from sboom_lan._parsers import track_from_state

COMMANDS = {'play':'media_play', 'pause':'media_pause', 'previous':'media_prev',
            'next':'media_next', 'mute':'media_mute', 'unmute':'media_unmute'}
POLL_SECONDS = 12


class RemoteError(Exception):
    """Only fixed, user-facing text may leave the service."""


@dataclass(frozen=True)
class Pairing:
    client_id: str
    token: str = field(repr=False)
    pin: str = field(repr=False)

    def __post_init__(self):
        uuid.UUID(self.client_id)
        if (not isinstance(self.token, str) or not 16 <= len(self.token) <= 8192
                or not re.fullmatch('[a-f0-9]{64}', self.pin)):
            raise ValueError('Pairing')


async def keychain(action, room_key, pairing=None):
    if not re.fullmatch('[a-f0-9]{16}', room_key) or action not in {'load','save','delete'}:
        raise RemoteError('Неверный запрос к Связке ключей.')
    try:
        payload = json.dumps(vars(pairing)).encode() if pairing else b''
        data = await item(action, room_key, payload)
        if action == 'load':
            if data is None:
                raise RemoteError('В Связке ключей нет этой колонки. Начните сопряжение.')
            return Pairing(**json.loads(data))
    except (OSError, ValueError, TypeError, AttributeError):
        raise RemoteError('Связка ключей macOS недоступна. Проверьте разрешение на доступ.') from None


class LocalClient(SberSpeakerClient):
    async def open(self, expected):
        # The first local pairing uses physical confirmation. If the Sber ID
        # certificate is available, check it too. Never send a token before pinning.
        host = private_address(self.host)
        logger = logging.Logger('remote-ws', logging.CRITICAL)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        self._ws = await websockets.connect(
            f'wss://{host}:20000/', ssl=await asyncio.to_thread(self._make_ssl_context),
            proxy=None, user_agent_header=DEFAULT_USER_AGENT, max_size=2**20, logger=logger,
            open_timeout=6, close_timeout=1, ping_interval=20, ping_timeout=10)
        tls = self._ws.transport.get_extra_info('ssl_object')
        cert = tls.getpeercert(binary_form=True) if tls else None
        pin = hashlib.sha256(cert).hexdigest() if cert else ''
        if not pin or (expected and not hmac.compare_digest(expected, pin)):
            raise RemoteError('Сертификат колонки изменился. Подключение отклонено.')
        self._disconnected.clear()
        return pin


def text(value):
    return value[:180] if isinstance(value, str) else ''


def seconds(value):
    return value if type(value) is int and 0 <= value <= 864000 else None


class Remote:
    def __init__(self, key, vault=None):
        self.store = vault.pairing if vault else keychain
        self.key = key
        self.auth = self.client = self.task = None
        self.phase = 'off'
        self.note = ''
        self.info = {}
        self.lock = asyncio.Lock()
        self.io = asyncio.Lock()
        self.saved = False

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    @property
    def ready(self):
        return (self.phase == 'ready' and self.client is not None
                and not self.client.disconnected.is_set() and self.running)

    def snapshot(self):
        return dict(phase=self.phase, note=self.note, paired=self.auth is not None,
                    saved=self.saved, **(self.info if self.ready else {}))

    def apply_track(self, track):
        if track is None:
            return
        self.info.update(title=text(track.title or track.station_name),
                         artist=', '.join(text(s) for s in track.artists[:6]),
                         media=text(track.media_source or track.provider),
                         playing=track.playing if track.playing_known else None,
                         position=seconds(track.position_sec), duration=seconds(track.duration_sec),
                         trackAt=int(time.time()))

    def apply_state(self, state):
        if state is None:
            return False
        if type(state.volume_percent) is int and 0 <= state.volume_percent <= 100:
            self.info['volume'] = state.volume_percent
        if type(state.muted) is bool:
            self.info['muted'] = state.muted
        if state.device and state.device.stereo_pair_active is not None:
            self.info['stereo'] = state.device.stereo_pair_active
        if state.raw_state_json:
            try:
                self.apply_track(track_from_state(json.loads(state.raw_state_json)))
            except (TypeError, ValueError, AttributeError):
                pass
        self.info['updated'] = int(time.time())
        return state.volume_percent is not None or state.device is not None or state.muted is not None

    async def on_event(self, raw, parsed):
        body = parsed.get(ENVELOPE_FIELD_REQUEST_DATA)
        if not isinstance(body, dict):
            return
        if OP_GET_STATE in body:
            self.apply_state(self.client.parse_state(raw))
        if OP_GET_META_DATA in body:
            self.apply_track(self.client.parse_track(raw))

    async def poll(self):
        async with self.io:
            if not self.apply_state(await self.client.get_state()):
                raise RemoteError('Колонка не передала состояние. Проверьте сопряжение.')
            self.phase = 'ready'
        # Some sources, especially TV audio, provide no track metadata.
        try:
            async with asyncio.timeout(3):
                self.apply_track(await self.client.get_metadata())
        except (TimeoutError, ValueError, TypeError):
            pass
        if time.time() - self.info.get('trackAt', 0) > 30:
            for field_name in ('title','artist','media','playing','position','duration','trackAt'):
                self.info.pop(field_name, None)

    async def monitor(self, ip, mode, account_pin, remember):
        client = None
        try:
            if mode == 'restore':
                self.auth = await self.store('load', self.key)
                self.saved = True
            auth = self.auth
            if auth and account_pin and not hmac.compare_digest(account_pin, auth.pin):
                raise RemoteError('Ключ сохранён для другой колонки. Подключение отклонено.')
            client = LocalClient(ip, client_id=auth.client_id if auth else str(uuid.uuid4()),
                                 client_name='SberBoom Bridge', on_event=self.on_event)
            self.client = client
            pin = await client.open(auth.pin if auth else account_pin)
            if mode == 'pair':
                self.phase = 'pairing'
                async with asyncio.timeout(125):
                    token = await client.pair_with_button()
                self.auth = Pairing(client.client_id, token, pin)
            else:
                client.pin_access_token = auth.token
            self.phase = 'reading'
            client.start_listening()
            while not client.disconnected.is_set():
                try:
                    await self.poll()
                except Exception:
                    # A late status response must not close a live audio channel.
                    if client._raw_channel is None or client.disconnected.is_set():
                        raise
                    await asyncio.sleep(POLL_SECONDS)
                    continue
                if mode == 'pair' and remember:
                    remember = False
                    try:
                        await self.store('save', self.key, self.auth)
                        self.saved = True
                    except RemoteError as error:
                        self.note = str(error)
                try:
                    await asyncio.wait_for(client.disconnected.wait(), POLL_SECONDS)
                except TimeoutError:
                    continue
            raise ConnectionError()
        except (PairTimeout, TimeoutError):
            self.note = ('Сопряжение не подтверждено. Повторите, когда колонка свободна.'
                         if self.phase == 'pairing' else 'Колонка не ответила вовремя.')
        except RemoteError as error:
            self.note = str(error)
        except Exception:
            self.note = 'Связь с пультом потеряна. Проверьте сеть и подключитесь снова.'
        finally:
            self.phase = 'off'
            self.client = None
            self.info.clear()
            if client:
                await client.close()

    async def disconnect(self, forget=False):
        if self.running:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None
        self.phase = 'off'
        self.note = ''
        if forget:
            self.auth = None
            self.saved = False

    def start(self, speaker, mode, account_pin, remember=False):
        if self.running or (mode == 'connect') != bool(self.auth):
            raise RemoteError('Сначала отключите пульт или выберите повторное подключение.')
        if not speaker.ip:
            raise RemoteError('Для пульта нужен адрес колонки в локальной сети.')
        self.phase = 'connecting'
        self.note = ''
        self.task = asyncio.create_task(self.monitor(speaker.ip, mode, account_pin, remember))

    async def control(self, action, data):
        if not self.ready:
            raise RemoteError('Сначала подключите пульт.')
        client = self.client
        value = data.get('value')
        if action == 'volume':
            if type(value) is not int or not 0 <= value <= 100:
                raise RemoteError('Нужна громкость от 0 до 100%.')
        elif action == 'seek':
            if type(value) is not int or not 0 <= value < (self.info.get('duration') or 0):
                raise RemoteError('Позиция вне текущего трека.')
        elif action not in COMMANDS:
            raise RemoteError('Неизвестная команда пульта.')
        async with self.io:
            if not self.ready or self.client is not client:
                raise RemoteError('Подключение изменилось. Проверьте состояние колонки.')
            try:
                async with asyncio.timeout(3):
                    if action == 'volume':
                        await self.client.set_volume(value)
                    elif action == 'seek':
                        await self.client.seek_to(value)
                    else:
                        await getattr(self.client, COMMANDS[action])()
            except Exception:
                raise RemoteError('Нет подтверждения доставки. Проверьте колонку перед повтором.') from None
        # Never retry playback commands. Pull fresh telemetry instead of assuming success.
        await asyncio.sleep(.25)
        try:
            await self.poll()
        except Exception:
            raise RemoteError('Команда отправлена. Не удалось обновить состояние колонки.') from None


class Remotes:
    """Automatic reconnection only uses existing keys, never physical pairing."""
    def __init__(self, vault=None):
        self.vault = vault
        self.paused = set()
        self.items = {}
        self.account_pins = {}

    def snapshot(self, key):
        info = self.items[key].snapshot() if key in self.items else {'phase': 'off'}
        if self.vault and not info.get('paired'):
            info['saved'] = self.vault.has(key)
        return info

    def running(self, key):
        return key in self.items and self.items[key].running

    def resume(self, key, speaker):
        remote = self.items.setdefault(key, Remote(key, self.vault))
        if not remote.running and not remote.lock.locked() and speaker.ip:
            remote.start(speaker,'connect' if remote.auth else 'restore',self.account_pins.get(key))

    async def close(self):
        await asyncio.gather(*(item.disconnect(forget=True) for item in self.items.values()))
        self.items.clear()
        self.account_pins.clear()

    async def handle(self, key, speaker, data, busy, fresh, *, memory_only=False):
        action = data.get('action')
        if not isinstance(action, str):
            raise RemoteError('Выберите действие.')
        remote = self.items.setdefault(key, Remote(key, self.vault))
        if remote.lock.locked():
            raise RemoteError('Дождитесь ответа на предыдущую команду.')
        if action in ('pair','save','forget') and data.get('confirmed') is not True:
            raise RemoteError('Подтвердите действие для выбранной комнаты.')
        async with remote.lock:
            if busy and action in ('disconnect','forget'):
                raise RemoteError('Пульт используется для передачи звука. Дождитесь её завершения.')
            if busy and action in ('play','pause','previous','next','seek'):
                raise RemoteError('Управляйте треками в источнике звука.')
            if action == 'disconnect':
                await remote.disconnect()
                self.paused.add(key)
            elif action == 'forget':
                self.paused.add(key)
                await remote.disconnect(forget=True)
                if not memory_only:
                    await remote.store('delete', key)
            elif action == 'save':
                if not remote.ready or not remote.auth:
                    raise RemoteError('Сначала подключите пульт.')
                await remote.store('save', key, remote.auth)
                remote.saved = True
                remote.note = ''
            elif action in ('pair','connect','restore'):
                if busy:
                    raise RemoteError('Дождитесь завершения передачи Bridge в этой комнате.')
                if action == 'pair':
                    if any(r.phase in ('connecting','pairing') for r in self.items.values()):
                        raise RemoteError('Завершите сопряжение первой колонки.')
                    if not fresh and key not in self.account_pins:
                        raise RemoteError('Обновите список колонок или подтвердите устройство через Сбер ID.')
                remote.start(speaker, action, self.account_pins.get(key), data.get('remember') is True)
                self.paused.discard(key)
            else:
                return await remote.control(action, data)
