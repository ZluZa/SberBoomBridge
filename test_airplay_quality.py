"""Real Opus encode/decode and SberCast sender, with no external device I/O."""
import asyncio
import json
import math
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import av
from bridge import Bridge
from cast_quality import TIMINGS, StartupClock
from receiver import encode_blocks
from sound import Room, read_rooms, save_rooms
from test_remote import ROOMS, eventually
from aiosber.sbercast import wire


async def blocks(count):
    for n in range(count):
        yield b''.join(struct.pack('<hh',int(8000*math.sin(i*.25)),int(6000*math.sin(i*.53)))
                       for i in range(n*960,(n+1)*960))


class QualityTests(unittest.IsolatedAsyncioTestCase):
    async def test_opus_rate_and_duration(self):
        for rate,packet_count in ((64,50),(128,100),(256,200)):
            stream=[packet async for packet in encode_blocks(blocks(50),rate)]
            self.assertEqual(len(stream),packet_count)
            self.assertTrue(all(len(packet)==160 for packet in stream))
            self.assertEqual(sum(map(len,stream))*8,rate*1000)
            decoder=av.CodecContext.create('libopus','r')
            decoder.sample_rate=48000
            decoder.layout='stereo'
            decoder.open()
            frames=[frame for p in stream for frame in decoder.decode(av.Packet(p))]
            self.assertTrue(all(f.sample_rate==48000 and f.layout.name=='stereo' for f in frames))
            self.assertEqual(sum(f.samples for f in frames),48000)

    def test_preferences(self):
        path=Path(self.enterContext(tempfile.TemporaryDirectory()))/'rooms.json'
        path.write_text('{"a":{"label":"A","volume":43}}')
        room=read_rooms(path)['a']
        self.assertEqual(room.air_bitrate,64)
        self.assertEqual(room.air_latency,'stable')
        save_rooms({'a':room,'b':Room(airBitrate=128,airLatency='fast'),
                    'c':Room(airBitrate=256,airLatency='minimum')},path)
        rooms=read_rooms(path)
        self.assertEqual((rooms['a'].mix.volume,rooms['a'].air_bitrate,rooms['b'].air_bitrate),(43,64,128))
        self.assertEqual(rooms['c'].air_bitrate,256)
        self.assertEqual([rooms[k].air_latency for k in 'abc'],['stable','fast','minimum'])
        for bad in (True,0,'custom',None,[]):
            with self.assertRaises(ValueError):
                Room(airLatency=bad)
        for bad in (True,64.0,192,320,'128',None):
            with self.assertRaises(ValueError):
                Room(airBitrate=bad)

    async def test_sender_start_pacing_and_snapshot(self):
        await self.check_sender(128,10)

    async def test_sender_256(self):
        await self.check_sender(256,5)

    async def test_fast_at_standard_rate(self):
        await self.check_sender(64,20,'fast')

    async def test_minimum_at_music_rate(self):
        await self.check_sender(128,10,'minimum')

    async def test_initial_clock_only(self):
        async def factory(clock):
            def reply(packet,addr):
                if packet[0]==17:
                    seq=struct.unpack('<BH',packet)[1]
                    clock.datagram_received(struct.pack('<BHQ',18,seq,time.monotonic_ns()//1000),addr)
            return SimpleNamespace(sendto=reply,close=lambda:None)
        for mode in ('fast','minimum'):
            clock=StartupClock(endpoint_factory=factory,probe_interval=TIMINGS[mode].probe_ms/1000)
            lease=await clock.async_acquire(ROOMS[0].ip)
            try:
                self.assertEqual(lease.estimate.samples,3)
                self.assertEqual(clock._interval,.25)
            finally:
                await lease.async_close()

    async def check_sender(self,bitrate,frame_ms,latency='stable'):
        b=Bridge()
        self.addAsyncCleanup(b.close)
        s=ROOMS[0]
        key=b.key(s)
        b.speakers={key:s}
        b.rooms={key:Room(airBitrate=bitrate,airLatency=latency)}
        b.backend=AsyncMock()
        b.backend.async_devices.return_value=[SimpleNamespace(product='sberboom',
            canonical_id=s.identity,token='fake')]
        b.action='air2'
        b.active=key
        messages=[]
        starts=[]
        conn=AsyncMock()
        async def send(message):
            envelope=wire.fields(message)
            command=wire.fields(wire.fields(envelope[8])[1])
            messages.append(wire.fields(command[160]))
            if 4 in messages[-1]:
                starts.append(time.monotonic())
            conn.recv.return_value=wire.field(1,3)+wire.field(2,envelope[2])+wire.field(6,b'')
        conn.send.side_effect=send
        lease=SimpleNamespace(estimate=SimpleNamespace(offset_us=-13000),running_estimate=True,
                              async_close=AsyncMock())
        datagrams=[]
        arrivals=[]
        def capture(data):
            arrivals.append(time.monotonic())
            datagrams.append(data)
        udp=SimpleNamespace(local_ip='10.254.253.100',port=44000,async_send=AsyncMock(side_effect=capture),
                            close=lambda:None)
        self.enterContext(patch('aiosber.sbercast.SberCastSession._connect',new=AsyncMock(return_value=conn)))
        self.enterContext(patch('aiosber.sbercast.session.StarPtpClock.async_acquire',new=AsyncMock(return_value=lease)))
        # Retain actual session selection, packetization, pacing and ACK handling.
        original=b.session
        async def open_session(*args,**kwargs):
            session=await original(*args,**kwargs)
            if not starts:
                self.assertEqual(session._clock._interval,TIMINGS[latency].probe_ms/1000)
            session._datagram_factory=AsyncMock(return_value=udp)
            return session
        b.session=open_session
        b.task=asyncio.create_task(b.play_airplay(s,blocks(10)))
        await eventually(lambda:len(datagrams)>0 or b.task.done())
        if b.task.done():
            await b.task
        with patch('bridge.save_rooms'):
            b.configure(key,{'airBitrate':64,'airLatency':'stable'})
        d=b.devices()[key]
        self.assertEqual((d['streamBitrate'],d['airBitrate']),(bitrate,64))
        self.assertEqual((d['streamLatency'],d['airLatency']),(latency,'stable'))
        await b.task
        self.assertIsNone(b.stream_latency)
        self.assertIsNone(b.stream_rate)
        self.assertEqual(len(messages),2)
        start=wire.fields(messages[0][4])
        self.assertAlmostEqual(start[2]-starts[0]*1000,TIMINGS[latency].lead_ms,delta=50)
        self.assertAlmostEqual((arrivals[0]-starts[0])*1000,TIMINGS[latency].warmup_ms,delta=100)
        self.assertGreaterEqual(time.monotonic()*1000,start[2]+199)
        self.assertIn(5,messages[1])
        cfg=json.loads(start[1])
        self.assertEqual(cfg['udpSettings']['opusFrameSizeMs'],frame_ms)
        self.assertEqual(cfg['udpSettings']['port'],44000)
        self.assertEqual(cfg['sampleRate'],48000)
        self.assertEqual(wire.fields(start[3])[1],s.identity.encode())
        self.assertEqual(len(datagrams),200//frame_ms)
        for i,p in enumerate(datagrams):
            self.assertEqual(len(p),168)
            self.assertEqual(struct.unpack('<II',p[:8]),(i,i*48*frame_ms))
        self.assertEqual(b.frames,200//frame_ms)
        datagrams.clear()
        messages.clear()
        await b.play_airplay(s,blocks(10))
        self.assertAlmostEqual(wire.fields(messages[0][4])[2]-starts[1]*1000,910,delta=50)
        self.assertEqual(json.loads(wire.fields(messages[0][4])[1])['udpSettings']['opusFrameSizeMs'],20)
        self.assertEqual(len(datagrams),10)
        self.assertEqual(struct.unpack('<II',datagrams[1][:8]),(1,960))
