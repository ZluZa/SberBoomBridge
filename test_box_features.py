"""Isolated Android routes, fake speech and PCM. Never opens a real receiver."""
import asyncio
import contextlib
import socket
import base64
import hashlib
import io
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch, AsyncMock

from aiohttp.test_utils import TestClient,TestServer
from bridge import Bridge
from android.vault import Vault
from android.voice import BoxQuestions
from android.box_audio import PCMFile, play
from android.publish import record
from chatgpt_plan import Session
from sberbox import make_app, HOST
from sound import Room, read_rooms, save_rooms
from test_remote import ROOMS


class BoxFeatures(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.b = Bridge(vault=Vault(self.home/'vault'))
        self.b.rooms = {}
        self.key = self.b.key(ROOMS[0])
        self.enterContext(patch('bridge.with_cache', return_value=(ROOMS, [])))
        auth = base64.b64encode(b'bridge:demo').decode()
        self.headers = {'Host':HOST, 'Origin':'http://'+HOST, 'Authorization':'Basic '+auth,
                        'X-Speaker':self.key, 'X-Bridge':'local'}
        app = make_app(hashlib.sha256(b'demo').hexdigest(), bridge=self.b)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_auto_remote(self):
        store = self.home/'rooms'
        await self.b.vault.item('save',self.key,b'demo')
        self.b.restore_enabled = True
        with patch('bridge.save_rooms',side_effect=lambda r:save_rooms(r,store)), \
                patch.object(self.b.remotes,'resume') as resume:
            for setting in (False,True):
                r = await self.client.post('/do/mix',headers=self.headers,json={'autoRemote':setting})
                self.assertEqual(r.status,200)
                self.b.rooms = read_rooms(store)
                self.assertIs(self.b.room(self.key).auto_remote,setting)
                self.b.resume_saved()
                self.assertEqual(resume.called,setting)
                self.assertTrue(self.b.vault.has(self.key))
            self.assertEqual((await self.client.post('/do/mix',headers=self.headers,
                                                     json={'autoRemote':'yes'})).status,400)

    async def test_box_guard(self):
        for kind in ('boxTest','boxFile','boxAir','boxSpotify'):
            r=await self.client.post('/do/'+kind,headers=self.headers)
            self.assertEqual(r.status,428)
        h={**self.headers,'X-Direct-Audio':'once'}
        with patch('android.box_audio.support',return_value={'output':True,'air1':False,'spotify':False}), \
                patch('android.box_audio.run',new_callable=AsyncMock) as send:
            self.assertEqual((await self.client.post('/do/boxFile',headers=h)).status,400)
            self.assertEqual((await self.client.post('/do/boxAir',headers=h)).status,400)
            self.assertEqual((await self.client.post('/do/boxSpotify',headers=h)).status,400)
            send.assert_not_called()
            self.assertEqual((await self.client.post('/do/boxTest',headers=h)).status,200)
            await self.b.task
            send.assert_awaited_once()

    async def test_cast_requires_account_and_bound_output(self):
        h={**self.headers,'X-Direct-Audio':'once','X-Output':'speaker'}
        with patch('android.box_audio.support',return_value={'output':False,'air1':True,'spotify':True}), \
                patch('android.box_audio.run',new_callable=AsyncMock) as send:
            for a in ('boxTest','boxAir','boxSpotify','boxFile'):
                self.assertEqual((await self.client.post('/do/'+a,headers=h,data=b'abc')).status,400)
            self.b.backend=AsyncMock()
            self.b.account[self.key]=ROOMS[0]
            self.assertEqual((await self.client.post('/do/boxAir',headers={**h,'X-Output':'bad'})).status,400)
            for a in ('boxTest','boxAir','boxSpotify','boxFile'):
                res=await self.client.post('/do/'+a,headers=h,data=b'abc')
                self.assertEqual(res.status,200)
                state=await res.json()
                self.assertTrue(state['boxAudio']['casting'])
                self.assertFalse(state['boxPlaying'])
                await self.b.task
                send.assert_awaited_with(self.b,a,self.key,b'abc' if a=='boxFile' else None,True)

    async def test_cast_sink_both_receivers(self):
        from android import box_audio
        self.b.backend=AsyncMock()
        self.b.account[self.key]=ROOMS[0]
        self.b.speakers[self.key]=ROOMS[0]
        for action in ('boxAir','boxSpotify'):
            received=[]
            async def sink(speaker,blocks):
                self.assertEqual(speaker,ROOMS[0])
                async for block in blocks:
                    received.append(block)
            reader=asyncio.StreamReader()
            reader.feed_data(bytes(3528*5)+b'\x11\x01'*(1764*6)+bytes(3528*110))
            @contextlib.asynccontextmanager
            async def receiver(*args):
                yield reader
            self.b.play_airplay=AsyncMock(side_effect=sink)
            with patch.object(box_audio,'airplay',receiver), patch.object(box_audio.connect,'connect',receiver), \
                    patch.object(box_audio,'play') as local:
                job=asyncio.create_task(box_audio.run(self.b,action,self.key,None,True))
                try:
                    async with asyncio.timeout(6):
                        while len(received)<100 and not job.done():
                            await asyncio.sleep(.01)
                    self.assertGreaterEqual(len(received),100)
                    self.assertTrue(box_audio.audible(received[0]))
                    self.b.play_airplay.assert_awaited_once()
                    local.assert_not_called()
                finally:
                    job.cancel()
                    await asyncio.gather(job,return_exceptions=True)

    async def test_no_hdmi_fallback(self):
        from android import box_audio
        self.b.backend=AsyncMock()
        self.b.account[self.key]=ROOMS[0]
        self.b.speakers[self.key]=ROOMS[0]
        self.b.play_airplay=AsyncMock(side_effect=RuntimeError('confidential'))
        with patch.object(box_audio,'play') as local:
            await box_audio.run(self.b,'boxTest',self.key,None,True)
            local.assert_not_called()
        self.b.play_airplay.assert_awaited_once()
        self.assertIn('SberBoom',self.b.status)
        self.assertNotIn('confidential',self.b.status)

    async def test_connected_clock(self):
        from sberbox_clock import speaker_endpoint
        from unittest.mock import MagicMock
        route=MagicMock()
        route.__enter__.return_value.getsockname.return_value=('192.168.3.8',43210)
        udp=MagicMock()
        peer='192.168.3.40'
        with patch('sberbox_clock.socket.socket',side_effect=[route,udp]), \
                patch.object(asyncio.get_running_loop(),'create_datagram_endpoint',side_effect=OSError):
            with self.assertRaises(OSError):
                await speaker_endpoint(peer)(None)
        udp.setsockopt.assert_called_once_with(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        udp.bind.assert_called_once_with(('192.168.3.8',10001))
        udp.connect.assert_called_once_with((peer,10001))
        udp.close.assert_called_once()
        with self.assertRaises(ValueError):
            speaker_endpoint('127.0.0.1')

    async def test_pcm(self):
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as wav:
            wav.setparams((2,2,48000,0,'NONE',''))
            wav.writeframes(bytes(3840*2))
        stream.seek(0)
        pipe=self.home/'audio'
        os.mkfifo(pipe,0o600)
        fd=os.open(pipe,os.O_RDONLY|os.O_NONBLOCK)
        try:
            progress=[]
            async with PCMFile(stream,Room(volume=40)) as frames:
                await play(frames,progress.append,pipe)
            self.assertEqual(progress,[1,2])
            self.assertEqual(os.read(fd,8192),bytes(7680))
        finally:
            os.close(fd)

    async def test_auto_air(self):
        from android.box_audio import AutoAir
        path = self.home/'box-auto'
        auto = AutoAir(self.b,path)
        with patch.object(AutoAir,'listen',new_callable=AsyncMock) as listen:
            auto.start()
            self.assertIsNone(auto.task)
            await auto.configure(self.key, True)
            await auto.task
            self.assertEqual(listen.await_count, 1)
            await auto.close()
            auto.start()
            await auto.task
            self.assertEqual(auto.key,self.key)
            self.assertEqual(listen.await_count, 2)
            self.assertFalse(auto.cast)
            await auto.configure(self.key,True,True)
            await auto.close()
            auto.start()
            await auto.task
            self.assertTrue(auto.cast)
            self.assertEqual(auto.key,self.key)
            await auto.configure(self.key,False)
            self.assertFalse(path.exists())
            self.assertIsNone(auto.task)

    async def test_auto_air_consent(self):
        r=await self.client.post('/do/boxAuto',headers=self.headers,json={'enabled':True})
        self.assertEqual(r.status,428)

    async def test_air_timing(self):
        import contextlib
        from android import box_audio
        @contextlib.asynccontextmanager
        async def capture(path, *args, **kwargs):
            self.config = Path(args[1]).read_text()
            raise RuntimeError('test')
            yield
        with patch.object(box_audio, 'LOCAL', self.home), patch.object(box_audio, 'child', capture):
            for mode, value in [('stable','0.000'),('fast','-0.100'),('minimum','-0.250')]:
                with self.assertRaisesRegex(RuntimeError,'test'):
                    async with box_audio.airplay(mode):
                        self.fail()
                self.assertIn('audio_backend_latency_offset_in_seconds = '+value+';', self.config)
            with self.assertRaises(KeyError):
                async with box_audio.airplay('unsupported'):
                    self.fail()

    async def test_spotify_discovery(self):
        from android import connect
        info = connect.record('192.168.3.184')
        self.assertEqual(info.port,7126)
        self.assertEqual(info.properties,{b'CPath':b'/', b'VERSION':b'1.0'})
        self.assertEqual(info.parsed_addresses(),['192.168.3.184'])
        reader=asyncio.StreamReader()
        with patch('android.connect.aiohttp.ClientSession') as session:
            response=session.return_value.__aenter__.return_value
            from unittest.mock import MagicMock
            response.get=MagicMock()
            reply=response.get.return_value.__aenter__.return_value
            reply.status=200
            reply.json.return_value=dict(remoteName='other',status=101)
            with self.assertRaises(RuntimeError):
                await connect.ready(reader)
            reply.json.return_value=dict(remoteName=connect.NAME,status=101)
            await connect.ready(reader)
            reader.feed_eof()
            with self.assertRaises(RuntimeError):
                await connect.ready(reader)

    def test_raop(self):
        info=record('192.168.3.184','001122334455@Bridge','_raop._tcp','7125','pw=false')
        self.assertEqual(info.port,7125)
        self.assertEqual(info.parsed_addresses(),['192.168.3.184'])
        with self.assertRaises(ValueError):
            record('192.168.3.184','Bridge','_http._tcp','15183')

    def voice(self):
        self.b.account[self.key]=ROOMS[0]
        self.b.backend=AsyncMock()
        self.b.chatgpt.session=Session('fake','','',0,{'one':'Test'},'session')
        self.b.chatgpt.ask=AsyncMock(return_value='Ответ')
        self.b.session=AsyncMock(return_value=AsyncMock())

    async def test_fixed_room(self):
        self.voice()
        trial=BoxQuestions(self.b,self.key,'one','session')
        with patch('android.voice.asyncio.sleep',new_callable=AsyncMock):
            self.assertTrue(await trial.speak('Вопрос'))
            self.b.session.assert_awaited_once_with(ROOMS[0])
            self.b.speech_session='new'
            self.assertFalse(await trial.speak('Привет'))
            self.assertEqual(self.b.chatgpt.ask.await_count,1)

    async def test_trial(self):
        async def post(**data):
            return await self.client.post('/voice-trial',headers=self.headers,json=data)
        self.assertEqual((await post(action='start')).status,428)
        start=dict(action='start',confirmed=True,model='one',generation='session')
        self.assertEqual((await post(**start)).status,400)
        self.voice()
        started=asyncio.Event()
        async def fake(t,free,publish):
            publish('private-draft')
            started.set()
            await asyncio.Event().wait()
        with patch('android.voice.run_trial',side_effect=fake):
            r=await post(**start)
            self.assertEqual(r.status,200)
            await asyncio.wait_for(started.wait(),3)
            self.assertEqual((await post(**start)).status,409)
            state=await (await self.client.get('/state',headers=self.headers)).json()
            self.assertTrue(state['voiceTrial']['ready'])
            self.assertNotIn('private-draft',json.dumps(state))
            self.assertEqual((await (await post(action='code')).json())['scenario'],'private-draft')
            self.assertEqual((await post(action='stop')).status,200)
            self.assertEqual((await post(action='code')).status,409)
