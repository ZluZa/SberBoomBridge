"""Exercise both sides of the local control channel without a real sender or audio."""
import asyncio
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp.test_utils import TestClient,TestServer
from bridge import Bridge, application, HOST, URL
from airplay_sender import AirPlaySender
from airplay_volume import AirPlayVolume
from test_remote import eventually, ROOMS


class Level:
    def __init__(self,value):
        self.ready=True
        self.client=self
        self.io=asyncio.Lock()
        self.value=value
        self.commands=[]

    async def get_state(self):
        return SimpleNamespace(volume_percent=self.value)

    async def set_volume(self,value):
        self.commands.append(value)
        self.value=value

    def apply_state(self,state):
        pass


class VolumeTest(unittest.IsolatedAsyncioTestCase):
    key='0123456789abcdef'

    def setUp(self):
        self.path=Path(self.enterContext(tempfile.TemporaryDirectory()))/'levels.json'
        self.volume=AirPlayVolume(self.path)
        self.r=Level(50)
        self.frames=[]

    def play(self):
        return self.volume.playback(self.key,self.r,self.frames.append)

    async def test_no_packet_no_change(self):
        async with self.play() as progress:
            progress(0)
        self.assertEqual(self.r.commands,[])
        self.assertFalse(self.path.exists())

    async def test_unreadable_journal_never_raises_volume(self):
        self.path.write_text('{')
        self.volume=AirPlayVolume(self.path)
        async with self.play() as progress:
            progress(1)
            await asyncio.sleep(.01)
        self.assertEqual(self.r.commands,[])
        self.assertEqual(self.path.read_text(),'{')

    async def test_missing_or_already_full(self):
        for v in (None,True,100,-1,102):
            self.r.value=v
            async with self.play() as progress:
                progress(1)
                await asyncio.sleep(.01)
            self.assertEqual(self.r.commands,[])

    async def test_do_not_override_manual_adjustment_before_first_frame(self):
        async with self.play() as progress:
            self.r.value=25
            progress(1)
            await asyncio.sleep(.01)
        self.assertEqual(self.r.commands,[])

    async def test_cancelled_and_failed_stream(self):
        async def play(fail):
            async with self.play() as progress:
                progress(1)
                progress(2)
                await eventually(lambda:self.r.value==100)
                if fail:
                    raise ConnectionError
                await asyncio.Event().wait()
        t=asyncio.create_task(play(False))
        await eventually(lambda:self.r.value==100)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        self.r.value=0
        with self.assertRaises(ConnectionError):
            await play(True)
        self.assertEqual(self.r.commands,[100,50,100,0])
        self.assertEqual(self.frames,[1,2,1,2])
        self.assertEqual(AirPlayVolume(self.path).saved,{})

    async def test_recover_after_lost_remote(self):
        async with self.play() as progress:
            progress(1)
            await eventually(lambda:self.r.value==100)
            await self.volume.restore(self.key,self.r,recovery=True)
            self.assertEqual(self.r.value,100)
            self.r.ready=False
        new=AirPlayVolume(self.path)
        self.assertEqual(new.saved,{self.key:50})
        self.r.ready=True
        await new.restore(self.key,self.r,recovery=True)
        self.assertEqual(self.r.commands,[100,50])
        self.assertEqual(AirPlayVolume(self.path).saved,{})

    async def test_recovery_respects_later_adjustment(self):
        self.volume.persist(self.key,33)
        await self.volume.restore(self.key,self.r,recovery=True)
        self.assertEqual(self.r.commands,[])
        self.assertFalse(self.volume.saved)


class SenderTest(unittest.IsolatedAsyncioTestCase):
    async def test_command_during_poll(self):
        control = AirPlaySender()
        self.addCleanup(control.socket.close)
        self.addCleanup(control.child.close)
        control.session, control.id = 42, 'first'
        with patch.object(control, 'exchange', return_value=42) as send:
            async with control.lock:
                pending = asyncio.create_task(control.send('next','first'))
                await asyncio.sleep(0)
                self.assertFalse(pending.done())
                self.assertFalse(await control.send('next','first'))
            self.assertTrue(await pending)
            send.assert_awaited_once_with(4,42)
            async with control.lock:
                pending = asyncio.create_task(control.send('next','first'))
                await asyncio.sleep(0)
                control.session, control.id = 43, 'new'
            self.assertFalse(await pending)
            self.assertEqual(send.await_count, 1)

    async def test_room_and_sender_bound_commands(self):
        control=AirPlaySender()
        self.addCleanup(control.socket.close)
        self.addCleanup(control.child.close)
        child=control.child.dup()
        self.addCleanup(child.close)
        child.setblocking(False)
        calls=[]
        session=42
        async def receiver():
            loop=asyncio.get_running_loop()
            while True:
                seq,op,expected=struct.unpack('=III',await loop.sock_recv(child,12))
                if op!=99:
                    calls.append((op,expected))
                ok=op==99 or expected==session
                await loop.sock_sendall(child,struct.pack('=II',seq,session if ok else 0))
        job=asyncio.create_task(receiver())
        async def cleanup():
            job.cancel()
            await asyncio.gather(job,return_exceptions=True)
        self.addAsyncCleanup(cleanup)
        b=Bridge()
        self.enterContext(patch('bridge.with_cache',return_value=(ROOMS,[])))
        key,other=map(b.key,ROOMS)
        async with TestClient(TestServer(application(b))) as http, control.monitor(), b.sender(key,control):
            await eventually(lambda:control.id)
            first=control.id
            self.assertEqual(b.devices()[key]['airSender'],first)
            self.assertFalse(b.devices()[other]['airSender'])
            async def post(cmd,k=key,sender=first):
                h={'Host':HOST,'Origin':URL,'X-Bridge':'local','X-Speaker':k}
                data=dict(action='airCommand',command=cmd,sender=sender)
                return (await http.post('/remote',headers=h,json=data)).status
            self.assertEqual(await post('next',other),400)
            self.assertEqual(await post('volume'),400)
            self.assertEqual(await post('next',sender='old'),400)
            for op in ('previous','toggle','next'):
                self.assertEqual(await post(op),200)
            self.assertEqual(calls,[(5,42),(2,42),(4,42)])
            session=43
            await eventually(lambda:control.session==43)
            self.assertNotEqual(first,control.id)
            self.assertEqual(await post('next'),400)
            self.assertEqual(await post('next',sender=control.id),200)
            self.assertEqual(calls[-1],(4,43))
        self.assertFalse(control.id)
        self.assertFalse(b.senders)
