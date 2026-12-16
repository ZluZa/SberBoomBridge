"""Simulate two isolated StarOS peers. No LAN, credentials or keychain access."""
import asyncio
import json
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

from aiohttp.test_utils import TestClient, TestServer
from bridge import Bridge, application, HOST, URL
from aiosber.sbercast import wire
from speakers import Speaker
from lan_remote import Pairing
from sboom_lan._tlv import field, decode_repeated

ROOMS = [Speaker('Тест А','0.0.1','sberboom_first','10.254.253.2'),
         Speaker('Тест Б','0.0.1','sberboom_second','10.254.253.3')]


def reply(op, inner, request_id=None):
    raw = field(5, 2, field(op, 2, inner))
    if request_id:
        raw = field(2, 2, request_id) + raw
    return raw


class Peer:
    """Fake websocket transport. Use upstream framing, dispatch, requests and parsers."""
    def __init__(self, number=0, confirm=True):
        self.cert = f'test certificate {number}'.encode()
        self.token = f'fictional-key-for-tests-{number}'.encode()
        self.transport = SimpleNamespace(get_extra_info=lambda key: self)
        self.received = asyncio.Queue()
        self.actions = []
        self.confirm = confirm
        self.closed = False
        self.cast_messages = []
        self.volume = [27,64][number]
        self.muted = False
        self.playing = True
        self.title = ['Ночной экспресс','Утренний эфир'][number]
        self.position = 15

    def getpeercert(self, binary_form):
        return self.cert

    async def close(self):
        self.closed = True
        self.received.put_nowait(None)

    async def recv(self):
        return await self.received.get()

    async def __aiter__(self):
        while (item := await self.recv()) is not None:
            yield item

    def push(self, op, data, req=None):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.received.put_nowait(reply(op,field(1,2,body),req))

    async def send(self, data):
        msg = decode_repeated(data)
        if msg.get(1)==[3] and 8 in msg:
            self.cast_messages.append(msg[2][0])
            self.received.put_nowait(wire.field(1,3)+wire.field(2,msg[2][0])+wire.field(6,b''))
            return
        op, records = next(iter(decode_repeated(msg[5][0]).items()))
        req = msg[2][0]
        self.actions.append(op)
        if op == 4:
            assert 3 not in msg
            self.received.put_nowait(reply(4,field(1,0,1),req))
            if self.confirm:
                self.received.put_nowait(reply(6,field(1,0,1)+field(2,2,self.token)))
            return
        assert msg[3][0] == self.token
        if op == 12:
            self.push(12,{'volume':{'percent':self.volume,'muted':self.muted},
                          'private':'should-not-leak','network':{'ip':'hidden-ip'}},req)
        elif op == 10:
            self.push(10,{'trackId':1234,'artists':[{'name':'Тест'}], 'title':self.title,
                          'playing':self.playing,'mediaSource':'MUSIC','duration':240,
                          'position':self.position},req)
        elif op == 14:
            self.volume=decode_repeated(records[0])[1][0]
        elif op == 15:
            self.position=decode_repeated(records[0])[1][0]
        elif op == 16:
            action=decode_repeated(records[0])[1][0]
            if action in (0,1):
                self.muted=action==0
            elif action in (4,5):
                self.playing=action==4
            elif action in (2,3):
                self.title='Другая запись'
            else:
                raise AssertionError('unexpected media command')
        else:
            raise AssertionError('unexpected operation')


async def eventually(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(.01)


class RemoteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.b=Bridge()
        self.peers=[Peer(),Peer(1)]
        self.keys=[self.b.key(s) for s in ROOMS]
        self.h={'Host':HOST,'Origin':URL,'X-Bridge':'local'}
        async def open_peer(url, **options):
            self.assertIsNone(options['proxy'])
            return self.peers[[f'wss://{s.ip}:20000/' for s in ROOMS].index(url)]
        self.ws=self.enterContext(patch('lan_remote.websockets.connect',side_effect=open_peer))
        self.vault=self.enterContext(patch('lan_remote.keychain',new_callable=AsyncMock))
        self.enterContext(patch('bridge.with_cache',return_value=(ROOMS,[])))
        self.http=TestClient(TestServer(application(self.b)))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def post(self, i, action, status=200, **extra):
        r=await self.http.post('/remote',json={'action':action, **extra},
            headers={**self.h,'X-Speaker':self.keys[i]})
        self.assertEqual(status,r.status,await r.text() if r.status!=status else '')
        return (await r.json()) if status==200 else None

    def info(self,i):
        return self.b.devices()[self.keys[i]]['remote']

    async def pair(self,i):
        await self.post(i,'pair',confirmed=True)
        await eventually(lambda:self.info(i).get('title')==self.peers[i].title)

    async def test_no_automatic_connection(self):
        await self.b.scan()
        for _ in range(2):
            await self.http.get('/state',headers=self.h)
        r=await self.http.post('/remote',json={'action':'pair','confirmed':True},headers={'Host':HOST})
        self.assertEqual(r.status,403)
        await self.post(0,'pair',400)
        await self.post(0,'volume',400,value=0)
        self.ws.assert_not_called()
        self.vault.assert_not_called()

    async def test_independent_controls_without_unlock(self):
        await self.pair(0)
        await self.pair(1)
        self.assertEqual([self.info(i)['volume'] for i in range(2)],[27,64])
        self.assertEqual(self.info(0)['duration'],240)
        await self.post(0,'arm',400)
        for v in [True, -1, 101, '10']:
            await self.post(0,'volume',400,value=v)
        await self.post(0,'seek',400,value=240)
        await self.post(0,'unknown',400)
        self.assertEqual(self.peers[0].actions,[4,12,10])
        await self.post(0,'volume',value=20)
        await self.post(0,'mute')
        self.assertTrue(self.info(0)['muted'])
        await self.post(0,'unmute')
        await self.post(0,'seek',value=42)
        await self.post(0,'pause')
        self.assertFalse(self.info(0)['playing'])
        await self.post(0,'play')
        await self.post(0,'next')
        await self.post(0,'previous')
        self.assertEqual(self.info(0)['position'],42)
        self.assertEqual(self.info(0)['volume'],20)
        self.assertEqual(self.info(0)['title'],'Другая запись')
        self.assertTrue(self.info(0)['playing'])
        self.assertEqual(self.peers[1].actions,[4,12,10])
        response=json.dumps(self.b.state())
        for secret in ['fictional-key','should-not-leak','hidden-ip']:
            self.assertNotIn(secret,response)
        await self.post(0,'disconnect')
        await self.post(0,'pause',400)
        self.assertTrue(self.peers[0].closed)
        self.assertEqual(self.info(1)['phase'],'ready')
        self.assertFalse(self.peers[1].closed)
        self.vault.assert_not_called()

    async def test_cancel_pending_pair(self):
        self.peers[0].confirm=False
        await self.post(0,'pair',confirmed=True)
        await eventually(lambda:self.info(0)['phase']=='pairing')
        await self.post(1,'pair',400,confirmed=True)
        await self.post(0,'disconnect')
        self.assertFalse(self.info(0)['paired'])
        self.assertTrue(self.peers[0].closed)
        self.assertEqual(self.peers[0].actions,[4])

    async def test_pin_changed(self):
        await self.pair(0)
        await self.post(0,'disconnect')
        self.peers[0]=Peer(1)
        await self.post(0,'connect')
        await eventually(lambda:self.info(0)['phase']=='off')
        self.assertIn('Сертификат',self.info(0)['note'])
        self.assertFalse(self.peers[0].actions)

    async def test_vault_reconnect_is_read_only(self):
        await self.pair(0)
        await self.post(0,'save',confirmed=True)
        self.vault.assert_awaited_once()
        credential=self.vault.await_args.args[2]
        self.assertIsInstance(credential,Pairing)
        self.assertNotIn('fictional-key',repr(credential))
        self.vault.return_value=credential
        await self.b.remotes.close()
        self.peers[0]=Peer()
        await self.post(0,'restore')
        await eventually(lambda:self.info(0).get('volume')==27)
        self.assertEqual(self.peers[0].actions,[12,10])
        await self.post(0,'pause')
        self.assertFalse(self.info(0)['playing'])
        await self.post(0,'forget',confirmed=True)
        self.vault.assert_awaited_with('delete',self.keys[0])

    async def test_push_disconnect_and_no_replay(self):
        await self.pair(0)
        self.peers[0].push(12,{'volume':{'muted':True}})
        await eventually(lambda:self.info(0)['muted'])
        self.assertEqual(self.info(0)['volume'],27)
        await self.peers[0].close()
        await eventually(lambda:self.info(0)['phase']=='off')
        self.assertNotIn('volume',self.info(0))
        self.assertEqual(self.ws.call_count,1)

    async def test_cast_blocks_new_pairing_but_accepts_ready_remote(self):
        self.b.task=asyncio.create_task(asyncio.sleep(8))
        self.b.active=self.keys[0]
        await self.post(0,'pair',400,confirmed=True)
        self.ws.assert_not_called()
        await self.b.stop()
        await self.pair(0)
        self.b.backend=AsyncMock()
        self.b.run=AsyncMock()
        r=await self.http.post('/do/air2',headers={**self.h,'X-Speaker':self.keys[0],'X-Direct-Audio':'once'})
        self.assertEqual(r.status,200)
        await self.b.task
        self.b.run.assert_awaited_once()

    async def test_saved_pairing_on_confirmation(self):
        await self.post(0,'pair',confirmed=True,remember=True)
        await eventually(lambda:self.info(0)['saved'])
        self.vault.assert_awaited_once()
        self.assertEqual(self.vault.await_args.args[:2],('save',self.keys[0]))

    async def test_shared_channel_during_cast(self):
        await self.pair(0)
        peer = self.peers[0]
        self.b.backend=AsyncMock()
        device=SimpleNamespace(product='sberboom',canonical_id=ROOMS[0].identity,
                               certificate='test',token='test',fingerprint=hashlib.sha256(peer.cert).hexdigest())
        self.b.backend.async_devices.return_value=[device]
        session=await self.b.session(ROOMS[0])
        lease=SimpleNamespace(estimate=SimpleNamespace(offset_us=12),running_estimate=True,async_close=AsyncMock())
        session._clock.async_acquire=AsyncMock(return_value=lease)
        udp=SimpleNamespace(local_ip='10.254.253.100',port=44000,async_send=AsyncMock(),close=lambda:None)
        session._datagram_factory=AsyncMock(return_value=udp)
        async def frames():
            for _ in range(12):
                yield bytes(160)
        with patch('aiosber.sbercast.session.token_expiry',return_value=float('inf')),patch('aiosber.sbercast.session.pinned_context'):
            self.b.active=self.keys[0]
            self.b.task=asyncio.create_task(session.async_play(frames()))
            await eventually(lambda:peer.cast_messages or self.b.task.done())
            if self.b.task.done():
                await self.b.task
            await self.post(0,'disconnect',400)
            await self.post(0,'forget',400,confirmed=True)
            await self.post(0,'pause',400)
            await self.post(0,'volume',value=32)
            await self.b.task
            await session.async_close()
        self.assertEqual(udp.async_send.await_count,12)
        self.assertEqual(len(peer.cast_messages),2)
        self.assertFalse(peer.closed)
        self.assertEqual(self.info(0)['volume'],32)
        self.assertEqual(self.ws.call_count,1)
        await self.post(0,'pause')
        self.assertFalse(self.info(0)['playing'])
