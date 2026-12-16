"""Simulate per-room endpoints, LAN remotes and audio. No real network audio."""
import asyncio
import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

from aiohttp.test_utils import TestClient,TestServer
from bridge import Bridge, application, HOST, URL
from auto_inputs import read_settings
from receiver import receiver_name
from test_remote import ROOMS, Peer, eventually


class Inputs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))/'inputs.json'
        self.b=b=Bridge(self.path)
        self.addAsyncCleanup(b.close)
        b.backend=AsyncMock()
        b.account={b.key(s):s for s in ROOMS}
        b.merge()
        self.a,self.c=b.account
        self.readers={}
        self.target=AsyncMock()
        b.session=AsyncMock(return_value=self.target)
        async def play(stream,on_progress):
            count=0
            async for packet in stream:
                self.assertEqual(len(packet),160)
                count+=1
                on_progress(count)
        self.target.async_play.side_effect=play
        @contextlib.asynccontextmanager
        async def source(*args,name,**kwargs):
            k=(name,'air2' if args else 'spotify')
            reader=self.readers[k]=asyncio.StreamReader()
            yield reader,''
        self.enterContext(patch('auto_inputs.receive',source))
        self.enterContext(patch('auto_inputs.spotify',source))
        self.enterContext(patch('auto_inputs.spotify_binary',return_value=True))
        self.enterContext(patch('bridge.with_cache',return_value=(ROOMS,[])))

    async def test_wait_then_cast_then_rearm(self):
        b=self.b
        for key in b.account:
            for kind in ('air2','spotify'):
                b.inputs.configure(key,kind,True)
        await b.inputs.sync()
        await eventually(lambda:len(self.readers)==4)
        self.assertFalse(b.state()['busy'])
        self.assertEqual(read_settings(self.path)[self.c],{'spotify','air2'})
        reader=self.readers['Тест А','air2']
        reader.feed_data(bytes(7680*4))
        await asyncio.sleep(.03)
        b.session.assert_not_called()
        reader.feed_data(b'\x00\x00\x00\x08'*(1920*6))
        await eventually(lambda:b.frames>0)
        self.assertEqual((b.active,b.action),(self.a,'air2'))
        self.readers['Тест Б','spotify'].feed_data(b'\x20\x20'*10000)
        await eventually(lambda:b.inputs.jobs[self.c,'spotify'].done())
        self.assertTrue(b.state()['busy'])
        self.assertEqual(b.active,self.a)
        reader.feed_data(bytes(7680*105))
        await eventually(lambda:not b.state()['busy'])
        self.assertFalse(b.inputs.jobs[self.a,'air2'].done())
        self.readers['Тест Б','air2'].feed_data(b'\x00\x00\x00\x08'*(1920*6))
        await eventually(lambda:b.active==self.c and b.frames>0)
        await b.stop()
        await b.inputs.sync()
        self.assertFalse(b.state()['busy'])
        self.assertEqual(self.target.async_close.await_count,2)

    async def test_restore_and_keep_remote(self):
        b=self.b
        peer=Peer()
        self.enterContext(patch('lan_remote.websockets.connect',new=AsyncMock(return_value=peer)))
        await b.remotes.handle(self.a,ROOMS[0],dict(action='pair',confirmed=True),False,True)
        await eventually(lambda:b.remotes.items[self.a].ready)
        auth=b.remotes.items[self.a].auth
        await b.remotes.close()
        self.enterContext(patch('lan_remote.keychain',new=AsyncMock(return_value=auth)))
        peer=Peer()
        self.enterContext(patch('lan_remote.websockets.connect',new=AsyncMock(return_value=peer)))
        b.inputs.configure(self.a,'remote',True)
        b.inputs.configure(self.a,'air2',True)
        b.inputs.configure(self.a,'airFull',True)
        await b.inputs.sync()
        await eventually(lambda:b.remotes.items[self.a].ready)
        self.assertNotIn(4,peer.actions)
        self.assertEqual(peer.volume,27)
        reader=self.readers['Тест А','air2']
        reader.feed_data(b'\x00\x00\x00\x08'*(1920*6))
        await eventually(lambda:b.frames>0)
        self.assertFalse(peer.closed)
        self.assertTrue(b.remotes.items[self.a].ready)
        await eventually(lambda:peer.volume==100)
        self.assertEqual(b.state()['devices'][self.a]['volumeBeforeAirPlay'],27)
        reader.feed_data(bytes(7680*105))
        await eventually(lambda:b.inputs.casting is None)
        self.assertEqual(peer.volume,27)
        self.assertEqual(peer.actions.count(14),2)
        await b.inputs.sync()
        await eventually(lambda:b.remotes.items[self.a].ready)
        self.assertFalse(peer.closed)
        self.assertNotIn(4,peer.actions)

    async def test_api(self):
        b=self.b
        h={'Host':HOST,'Origin':URL,'X-Bridge':'local','X-Speaker':self.a}
        async with TestClient(TestServer(application(b))) as client:
            data=dict(kind='air2',enabled=True)
            async def post(d):
                return await client.post('/do/input',headers=h,json=d)
            self.assertEqual((await post(data)).status,428)
            data['confirmed']=True
            self.assertEqual((await post(dict(data,enabled=1))).status,400)
            self.assertEqual((await post(dict(data,kind='unknown'))).status,400)
            self.assertEqual((await post(data)).status,200)
            await b.inputs.sync()
            self.assertIn((self.a,'air2'),b.inputs.jobs)
            self.assertEqual((await post(dict(data,enabled=False))).status,200)
            await b.inputs.sync()
            self.assertFalse(b.inputs.jobs)
            self.assertFalse(read_settings(self.path)[self.a])
            self.assertNotIn('"',receiver_name('x"; password="hidden'))
