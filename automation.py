"""Outbound MQTT Discovery connection. Never exposes the HTTP panel to the LAN."""
import asyncio
import contextlib
import json
from dataclasses import replace
import re
import ssl
import aiomqtt

ROOT = 'sberboom_bridge'
AVAIL = ROOT + '/availability'


def discovery(key, name, control):
    base = ROOT + '/' + key
    device = {'identifiers': [ROOT + '_' + key], 'name': name, 'manufacturer': 'Sber',
              'model': 'SberBoom'}
    entities = [
        ('binary_sensor', 'seen', 'Обнаружен в сети', dict(device_class='connectivity')),
        ('sensor', 'source', 'Источник Bridge', dict(icon='mdi:music')),
        ('sensor', 'stream', 'Передача Bridge', dict(icon='mdi:cast-audio')),
    ]
    if control:
        entities += [('number', 'volume', 'Громкость Bridge', dict(min=0, max=100, step=1,
                       unit_of_measurement='%', command_topic=base + '/volume/set')),
                     ('button', 'stop', 'Остановить звук Bridge', dict(command_topic=base + '/stop/set'))]
    else:
        entities.append(('sensor', 'level', 'Громкость Bridge', dict(unit_of_measurement='%')))
    for kind, field, title, extra in entities:
        uid = f'{ROOT}_{key}_{field}'
        config = dict(unique_id=uid, name=title, device=device, availability_topic=AVAIL, **extra)
        if kind != 'button':
            config.update(state_topic=base + '/state', value_template='{{ value_json.' + field + ' }}')
        yield f'homeassistant/{kind}/{uid}/config', json.dumps(config, ensure_ascii=False)


class Automation:
    def __init__(self):
        self.task = None
        self.status = 'Отключён'
        self.control = False

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.status = 'Отключён'
        self.control = False

    async def connect(self, bridge, host, port, user='', password='', tls=False, control=False):
        if (not all(isinstance(s, str) and len(s) <= 512 for s in (host,user,password))
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}',host)
                or type(port) is not int or not 1 <= port <= 65535
                or type(control) is not bool or type(tls) is not bool):
            raise ValueError('MQTT')
        await self.stop()
        self.status = 'Подключение'
        self.control = control
        self.task = asyncio.create_task(self.run(bridge, host, port, user, password, tls))

    async def run(self, bridge, host, port, user, password, tls):
        while True:
            try:
                async with aiomqtt.Client(host, port, username=user or None, password=password or None,
                        tls_context=ssl.create_default_context() if tls else None,
                        will=aiomqtt.Will(AVAIL, 'offline', retain=True), timeout=5,
                        max_queued_incoming_messages=32) as client:
                    await client.subscribe('homeassistant/status')
                    if self.control:
                        await client.subscribe(ROOT + '/+/+/set')
                    self.status = 'Подключён'
                    try:
                        await self.session(bridge, client)
                    finally:
                        with contextlib.suppress(aiomqtt.MqttError, TimeoutError):
                            async with asyncio.timeout(2):
                                await client.publish(AVAIL, 'offline', qos=1, retain=True)
            except (aiomqtt.MqttError, OSError, TimeoutError, ValueError):
                self.status = 'Нет связи · повтор через 15 с'
                await asyncio.sleep(15)

    async def session(self, bridge, client):
        last, configs = None, {}
        messages = aiter(client.messages)
        pending = asyncio.create_task(anext(messages))
        try:
            while True:
                current = {}
                for key, device in bridge.devices().items():
                    current.update(discovery(key, device['label'] or device['name'], self.control))
                if current != configs or last is None:
                    last = {}
                    # Clear stale control entities when reconnecting in read-only mode.
                    previous = set(configs)
                    for key in bridge.speakers:
                        previous.update(topic for topic, _ in discovery(key, '', not self.control))
                    for topic in previous - current.keys():
                        await client.publish(topic, b'', retain=True)
                    for topic, data in current.items():
                        if data != configs.get(topic):
                            await client.publish(topic, data, retain=True)
                    await client.publish(AVAIL, 'online', retain=True)
                    configs = current
                for key, device in bridge.devices().items():
                    state = dict(seen='ON' if device['seen'] else 'OFF',
                                 source=device['source'] or 'Нет', stream=device['activity'],
                                 volume=device['volume'], level=device['volume'])
                    if last.get(key) != state:
                        await client.publish(f'{ROOT}/{key}/state', json.dumps(state), retain=True)
                        last[key] = state
                done, _ = await asyncio.wait([pending], timeout=2)
                if done:
                    message = pending.result()
                    pending = asyncio.create_task(anext(messages))
                    if str(message.topic) == 'homeassistant/status':
                        configs.clear()
                        last = None
                    elif self.control and not message.retain:
                        await command(bridge, str(message.topic), message.payload)
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


async def command(bridge, topic, payload):
    parts = topic.split('/')
    if len(parts) != 4 or parts[0] != ROOT or parts[3] != 'set' or bridge.lock.locked():
        return
    _, key, action, _ = parts
    if key not in bridge.speakers:
        return
    async with bridge.lock:
        if action == 'stop' and payload == b'PRESS' and bridge.active == key:
            await bridge.stop()
        if action == 'volume' and re.fullmatch(rb'[0-9]{1,3}(?:\.0+)?', payload) and float(payload) <= 100:
            bridge.room(key).mix = replace(bridge.room(key).mix, volume=int(float(payload)))
