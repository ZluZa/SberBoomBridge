import asyncio
import io
import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch, AsyncMock

import av
import httpx
from aiohttp.test_utils import TestClient,TestServer
from answers import answer, AnswerError
from automation import discovery, command, ROOT
from bridge import Bridge, application, HOST, URL
from sound import Room, Mix, Equalizer, MusicFile, save_rooms, read_rooms
from speakers import Speaker, private_address


def samples(frequency):
    return b''.join(struct.pack('<hh', *([round(9000 * math.sin(i*2*math.pi*frequency/48000))]*2))
                    for i in range(960))


class PanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.b = Bridge()
        self.s = Speaker('Room A', '0.0', 'sberboom_test', '10.254.253.2')
        self.key = self.b.key(self.s)
        self.b.speakers = {self.key:self.s}
        self.b.rooms = {self.key:Room()}

    def test_mix(self):
        r = Room()
        eq = Equalizer(r)
        def rms(freq):
            frame = av.AudioFrame(format='s16',layout='stereo',samples=960)
            frame.sample_rate = 48000
            frame.planes[0].update(samples(freq))
            for _ in range(3):
                out = eq.apply(frame)
            return math.sqrt(sum(x*x for x, in struct.iter_unpack('<h',bytes(out.planes[0])[:3840]))/1920)
        base = rms(1000)
        r.mix = Mix(50)
        self.assertAlmostEqual(rms(1000)/base, 0.5, places=3)
        r.mix = Mix(100, (0,0,0,8,0,0,0))
        self.assertGreater(rms(1000), 2*rms(6000))
        r.mix = Mix(0)
        self.assertEqual(rms(1000), 0)

    async def test_music(self):
        raw = io.BytesIO()
        with wave.open(raw,'wb') as f:
            f.setparams((2,2,48000,0,'NONE',''))
            f.writeframes(samples(1000)*10)
        raw.seek(0)
        async with MusicFile(raw, Room(volume=70,bands=[3,0,0,0,1,1,-1])) as stream:
            packets = [packet async for packet in stream]
        self.assertGreaterEqual(len(packets), 10)
        self.assertTrue(all(len(p)==160 for p in packets))

    def test_settings(self):
        with tempfile.TemporaryDirectory() as home:
            path = Path(home)/'rooms.json'
            save_rooms({'a':Room('Тест Б', 30)},path)
            self.assertEqual(read_rooms(path)['a'].mix, Mix(30))
        for bad in [dict(volume=True),dict(volume=101),dict(bands=[10]*7),dict(bands=[0]*8)]:
            with self.assertRaises(ValueError):
                Room(**bad)

    async def test_monitor(self):
        fake = Speaker('Secondary','?','sberboom_second','')
        self.b.account[self.b.key(fake)] = fake
        with patch('bridge.with_cache',side_effect=[([self.s],[]),([],[self.s])]),patch('bridge.responds',return_value=True):
            await self.b.scan()
            self.assertTrue(self.b.devices()[self.key]['seen'])
            self.assertFalse(self.b.devices()[self.b.key(fake)]['address'])
            await self.b.scan()
            self.assertFalse(self.b.devices()[self.key]['seen'])
            self.assertTrue(self.b.devices()[self.key]['reachable'])
            self.assertNotIn(self.s.ip, str(self.b.state()))
        for value in ['127.0.0.1','169.254.10.1','example.org','8.8.8.8']:
            with self.assertRaises(ValueError):
                private_address(value)

    async def test_speech(self):
        target = AsyncMock()
        self.b.session=AsyncMock(return_value=target)
        await self.b.run('speak', self.s, 'Ужин готов')
        target.async_speak.assert_awaited_once_with('Ужин готов')
        target.async_play.assert_not_called()
        target.async_close.assert_awaited_once()

    async def test_spotify(self):
        reader=asyncio.StreamReader()
        reader.feed_data(samples(400)*48)
        reader.feed_eof()
        target=AsyncMock()
        frames=[]
        async def receive(stream,on_progress):
            async for frame in stream:
                frames.append(frame)
                on_progress(len(frames))
        target.async_play.side_effect=receive
        self.b.session=AsyncMock(return_value=target)
        with patch('bridge.spotify') as receiver:
            receiver.return_value.__aenter__.return_value = (reader,'')
            await self.b.run('spotify', self.s, None)
        self.assertTrue(50<=len(frames)<=53)
        self.assertTrue(all(len(f)==160 for f in frames))

    async def test_spotify_key_error(self):
        proc = AsyncMock()
        proc.stderr = asyncio.StreamReader()
        proc.stdout = asyncio.StreamReader()
        proc.stderr.feed_data(b'[ERROR librespot_core::audio_key] error audio key 0 1 private\n')
        proc.stderr.feed_eof()
        proc.stdout.feed_eof()
        self.b.session = AsyncMock(return_value=AsyncMock())
        with patch('receiver.child') as child, patch('receiver.spotify_binary', return_value=Path('mock')), \
                patch.object(proc,'terminate',new_callable=unittest.mock.Mock) as stop:
            child.return_value.__aenter__.return_value = proc
            await self.b.run('spotify', self.s, None)
            stop.assert_called_once()
        self.assertIn('ключ трека',self.b.status)
        self.assertNotIn('private',self.b.status)
        self.b.session.return_value.async_play.assert_not_called()

    async def test_models(self):
        with patch('answers.httpx.AsyncClient.post') as post:
            request=httpx.Request('POST','https://example.test')
            post.return_value=httpx.Response(200,request=request,json={'output':[{'type':'message',
                'content':[{'type':'output_text','text':'Привет'}]}]})
            self.assertEqual(await answer('тест','openai','placeholder-test'), 'Привет')
            self.assertFalse(post.call_args.kwargs['json']['store'])
            post.return_value=httpx.Response(200,request=request,json={'response':'Локально'})
            self.assertEqual(await answer('тест','ollama',model='test:1b'), 'Локально')
            self.assertEqual(post.call_args.args[0],'http://127.0.0.1:11434/api/generate')
            with self.assertRaises(AnswerError):
                await answer('тест','other')

    async def test_mqtt(self):
        self.assertFalse(any('command_topic' in data for _,data in discovery(self.key,'test',False)))
        self.assertEqual(sum('command_topic' in data for _,data in discovery(self.key,'test',True)),2)
        for action in ['air2','spotify','speak','file']:
            await command(self.b,f'{ROOT}/{self.key}/{action}/set', b'PRESS')
        self.assertIsNone(self.b.task)
        await command(self.b,f'{ROOT}/{self.key}/volume/set',b'22.0')
        self.assertEqual(self.b.room(self.key).mix.volume,22)
        await command(self.b,f'{ROOT}/{self.key}/volume/set',b'250')
        self.assertEqual(self.b.room(self.key).mix.volume,22)

    async def test_restart(self):
        event = asyncio.Event()
        headers = {'Host':HOST, 'Origin':URL, 'X-Bridge':'local'}
        with patch('bridge.with_cache', return_value=([self.s], [])):
            async with TestClient(TestServer(application(self.b, event))) as client:
                async def state():
                    return await (await client.get('/state', headers=headers)).json()

                current = await state()
                self.assertTrue(current['canRestart'])
                data = dict(instance=current['instance'], confirmed=True)

                async def post(body=data, h=headers):
                    return (await client.post('/restart', headers=h, json=body)).status

                self.assertEqual(await post(h={'Host':HOST}), 403)
                self.assertEqual(await post(dict(data, confirmed=False)), 412)
                self.assertEqual(await post(dict(data, instance='old')), 412)
                async with self.b.lock:
                    self.assertEqual(await post(), 409)
                async with self.b.ask_lock:
                    self.assertEqual(await post(), 409)
                self.b.task = asyncio.create_task(asyncio.sleep(60))
                self.assertFalse((await state())['canRestart'])
                self.assertEqual(await post(), 409)
                self.assertFalse(self.b.task.done())
                await self.b.stop()
                with patch.dict(self.b.remotes.items, {'other':AsyncMock(phase='pairing')}):
                    self.assertEqual(await post(), 409)
                self.assertFalse(event.is_set())
                self.assertEqual(await post(), 202)
                self.assertTrue(event.is_set())
                self.assertFalse((await state())['canRestart'])
                self.assertEqual(await post(), 409)
                self.assertEqual((await client.post('/do/scan', headers=headers)).status, 409)

    async def test_panel(self):
        self.b.backend=AsyncMock()
        self.b.account={self.key:self.s}
        headers={'Host':HOST,'Origin':URL,'X-Bridge':'local','X-Speaker':self.key}
        with patch('bridge.with_cache',return_value=([self.s],[])),patch('bridge.save_rooms'):
            async with TestClient(TestServer(application(self.b))) as client:
                for url in ['/panel.css','/panel.js','/boom.svg']:
                    r=await client.get(url,headers=headers)
                    self.assertEqual(r.status,200)
                    self.assertIn("style-src 'self'", r.headers['Content-Security-Policy'])
                for action in ['spotify','speak']:
                    r=await client.post('/do/'+action,headers=headers)
                    self.assertEqual(r.status,428)
                self.assertEqual((await client.post('/do/mix',headers=headers,json={'volume':25})).status,200)
                self.assertEqual(self.b.room(self.key).mix.volume,25)
                response=await client.post('/do/mix',headers=headers,json={'airBitrate':128})
                self.assertEqual((await response.json())['devices'][self.key]['airBitrate'],128)
                self.assertEqual((await client.post('/do/mix',headers=headers,json={'airBitrate':192})).status,400)
                self.assertEqual(self.b.room(self.key).mix.volume,25)
                self.assertEqual(self.b.room(self.key).air_bitrate,128)
                response=await client.post('/do/mix',headers=headers,json={'airLatency':'minimum'})
                d=(await response.json())['devices'][self.key]
                self.assertEqual((d['airLatency'],d['airBitrate'],d['volume']),('minimum',128,25))
                self.assertEqual((await client.post('/do/mix',headers=headers,json={'airLatency':0})).status,400)
                self.assertEqual(self.b.room(self.key).air_latency,'minimum')
                self.assertEqual((await client.post('/do/mix',headers=headers,json={'volume':-1})).status,400)
                self.assertEqual((await client.post('/do/address',headers=headers,json={'address':'1.1.1.1'})).status,400)
                self.assertEqual((await client.post('/ask',headers={'Host':HOST})).status,403)
