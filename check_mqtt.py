"""Integration check with an isolated MQTT broker on localhost:18889."""
import asyncio
import json
from unittest.mock import patch
import aiomqtt
from bridge import Bridge
from speakers import Speaker
from automation import ROOT, AVAIL


async def check():
    bridge = Bridge()
    speaker = Speaker('Test', '1', 'sberboom_demo', '10.254.253.1')
    with patch('bridge.with_cache', return_value=([speaker], [])):
        await bridge.scan()
    key = bridge.key(speaker)
    base = ROOT + '/' + key
    async with aiomqtt.Client('127.0.0.1', 18889) as watcher:
        await watcher.subscribe('#')
        try:
            async with asyncio.timeout(12):
                await bridge.ha.connect(bridge, '127.0.0.1', 18889, control=True)
                configs = set()
                async for msg in watcher.messages:
                    if msg.payload and str(msg.topic).startswith('homeassistant/'):
                        configs.add(json.loads(msg.payload)['unique_id'])
                    if str(msg.topic) == base + '/state':
                        state = json.loads(msg.payload)
                        assert len(configs) == 5 and state['seen'] == 'ON'
                        if state['volume'] == 37:
                            await bridge.ha.stop()
                            continue
                        await watcher.publish(base + '/volume/set', '37.0')
                    if str(msg.topic) == AVAIL and msg.payload == b'offline' and not bridge.ha.task:
                        assert bridge.room(key).mix.volume == 37
                        print('Discovery, state, volume and offline OK')
                        return
        finally:
            await bridge.ha.stop()


if __name__ == '__main__':
    asyncio.run(check())
