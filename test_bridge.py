import asyncio
import json
from urllib.parse import urlsplit, parse_qs
from native_login import launch_data
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock
from aiohttp.test_utils import TestClient,TestServer
from bridge import Bridge, application, HOST, URL, packets, PkceError, PkceParams, explain
from speakers import Speaker, records


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s = Speaker('Room A', '0.0', 'sberboom_123', '10.254.253.2')
        self.b = Bridge()

    def test_records(self):
        data = '''sberboom_123._staros._tcp SRV 0 0 20000 a.local. ; a
sberboom_123._staros._tcp TXT "name=Big boom" "id=123" "type=sberboom"
tv_001._staros._tcp SRV 0 0 20000 tv.local.
tv_001._staros._tcp TXT "id=001" "type=tv"'''
        self.assertEqual(list(records(data))[0][2]['name'], 'Big boom')
        for change in [('type=sberboom','type=tv'),('id=123','id=122'),('20000','443'),('a.local.', 'a.com.')]:
            self.assertFalse(list(records(data.replace(*change))))

    async def test_auth(self):
        self.b.pkce = PkceParams.generate()
        for value in ['https://example.com/', 'companionapp://host?state=a&code=secret']:
            with self.assertRaises(PkceError) as err:
                await self.b.login(value)
            self.assertNotIn('secret', explain(err.exception))
        self.assertNotIn(self.b.pkce.verifier, str(self.b.state()))

    async def test_target(self):
        self.b.backend = AsyncMock()
        self.b.backend.async_devices.return_value = [SimpleNamespace(canonical_id='tv_123',product='tv')]
        with self.assertRaises(LookupError):
            await self.b.session(self.s)

    async def test_private_launch(self):
        params = PkceParams.generate()
        request = launch_data(params)
        url = urlsplit(json.loads(request)['url'])
        self.assertEqual((url.scheme, url.netloc), ('https','online.sberbank.ru'))
        self.assertNotIn(params.verifier.encode(),request)
        self.assertEqual(parse_qs(url.query)['state'], [params.state])
        self.assertEqual(parse_qs(url.query)['redirect_uri'], ['companionapp://host'])

    async def test_wrong_callback(self):
        with patch('bridge.authorize', return_value='companionapp://host?state=bad&code=nope'), \
                patch('bridge.exchange_code_for_tokens') as exchange:
            await self.b.native_login()
            exchange.assert_not_called()
        self.assertFalse(self.b.state()['signed'])
        self.assertNotIn('nope',str(self.b.state()))
        self.assertIsNone(self.b.pkce)

    async def test_cancel_login(self):
        with patch('bridge.authorize', side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.b.native_login()
        self.assertIsNone(self.b.pkce)

    async def test_pcm(self):
        for version,n in [(1,44100*4),(2,48000*8)]:
            reader = asyncio.StreamReader()
            reader.feed_data(bytes(n))
            reader.feed_eof()
            frames = [f async for f in packets(reader,version)]
            self.assertTrue(48 <= len(frames) <= 50)
            self.assertTrue(all(len(p)==160 for p in frames))

    async def test_tone(self):
        target = AsyncMock()
        async def receive(frames, on_progress):
            n = 0
            async for f in frames:
                self.assertEqual(160,len(f))
                n+=1
                on_progress(n)
        target.async_play.side_effect = receive
        self.b.session = AsyncMock(return_value=target)
        await self.b.run('test', self.s, None)
        self.assertIn('завершена',self.b.status)
        self.assertGreaterEqual(self.b.frames,15)
        self.assertEqual(target.async_close.await_count,2)

    async def test_stop(self):
        self.b.task = asyncio.create_task(asyncio.sleep(50))
        await self.b.stop()
        self.assertFalse(self.b.state()['busy'])
        self.assertNotIn('pin',self.b.state())

    async def test_ui(self):
        with patch('bridge.with_cache',return_value=([self.s],[])):
            async with TestClient(TestServer(application(self.b))) as client:
                headers = {'Host':HOST, 'Origin':URL, 'X-Bridge':'local'}
                self.assertEqual((await client.get('/state')).status,403)
                self.assertEqual((await client.post('/do/begin',headers={'Host':HOST})).status,403)
                self.assertEqual((await client.get('/',headers=headers)).status,200)
                resp = await client.get('/state',headers=headers)
                self.assertNotIn(self.s.identity,await resp.text())
                self.assertEqual((await client.post('/do/test',headers=headers)).status,400)
                resp = await client.post('/do/begin',headers=headers)
                self.assertTrue((await resp.json())['url'].startswith('https://online.sberbank.ru/'))

    async def test_tv_protection(self):
        with patch('bridge.with_cache',return_value=([self.s],[])):
            self.b.backend = AsyncMock()
            self.b.run = AsyncMock()
            async with TestClient(TestServer(application(self.b))) as client:
                headers = {'Host':HOST, 'Origin':URL, 'X-Bridge':'local',
                           'X-Speaker': next(iter(self.b.speakers))}
                for action in ['air1','air2','test','file']:
                    r = await client.post('/do/'+action,headers=headers)
                    self.assertEqual(r.status,428)
                self.b.run.assert_not_called()
                self.assertEqual((await client.post('/do/probe',headers=headers)).status,200)
                await self.b.task
                self.b.run.assert_awaited_once_with('probe',self.s,None)
                self.assertEqual((await client.post('/do/test',headers={
                    **headers, 'X-Direct-Audio':'once'})).status,200)
                await self.b.task
                self.b.run.assert_awaited_with('test',self.s,None)
                self.assertEqual((await client.post('/do/air2',headers=headers)).status,428)
