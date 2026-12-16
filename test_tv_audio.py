import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from tv_audio import TV, TVError, target, power_state, notes, route_burst
from receiver import pcm_blocks, encode_blocks
from bridge import Bridge


class TVTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_tv_never_starts_output(self):
        tv = TV('10.254.253.8')
        tv.abi = 'aarch64-linux-android'
        tv.power = AsyncMock(return_value='unknown')
        tv.command = AsyncMock()
        with self.assertRaises(TVError):
            await tv.play(notes(), lambda _:None)
        tv.command.assert_not_awaited()

    async def test_player_transport_and_cleanup(self):
        from unittest.mock import Mock
        tv = TV('10.254.253.8')
        tv.abi = 'aarch64-linux-android'
        tv.power = AsyncMock(return_value='tv')
        for returncode in (0, 21):
            tv.command = AsyncMock()
            proc = Mock(returncode=returncode)
            proc.stdin.drain = AsyncMock()
            proc.wait = AsyncMock(return_value=returncode)
            with patch('tv_audio.asyncio.create_subprocess_exec',return_value=proc) as start:
                if returncode:
                    with self.assertRaises(TVError):
                        await tv.play(notes(),lambda n:None)
                else:
                    await tv.play(notes(),lambda n:None)
            remote = tv.command.await_args_list[0].args[2]
            self.assertRegex(remote,r'^/data/local/tmp/sberboom-audio-[a-f0-9]{20}$')
            self.assertEqual(start.await_args.args, (*tv.adb,'shell','-T',remote))
            self.assertEqual(proc.stdin.write.call_count,45)
            self.assertEqual(tv.command.await_args.args, ('shell','rm','-f',remote))

    def test_address(self):
        for addr in ('127.0.0.1','10.254.253.8:0','8.8.8.8','10.254.253.1;echo'):
            with self.assertRaises(ValueError):
                target(addr)
        self.assertEqual(target('10.254.253.8'),'10.254.253.8:5555')

    def test_power(self):
        self.assertEqual(power_state('mWakefulness=Awake\n Display Power: state=ON'),'tv')
        self.assertEqual(power_state('  mWakefulness=Asleep\nDisplay Power: state=OFF'),'sleep')
        for text in ('','mWakefulness=Dozing','mWakefulness=Awake\nDisplay Power: state=OFF',
                     'mWakefulness=Asleep\n Display Power: state=ON'):
            self.assertEqual(power_state(text),'unknown')

    async def test_unreachable(self):
        tv=TV('10.254.253.8')
        tv.command=AsyncMock(side_effect=TimeoutError)
        self.assertEqual(await tv.power(),'unknown')

    async def test_tv_only_probe(self):
        b=Bridge()
        b.session=AsyncMock()
        with patch('bridge.TV_ADDRESS') as addr,patch('bridge.TV') as make:
            addr.read_text.return_value='10.254.253.8'
            make.return_value=AsyncMock()
            await b.run('tvtest',None,None)
            b.session.assert_not_called()
            make.return_value.play.assert_awaited_once()

    async def test_signal(self):
        blocks=[x async for x in notes()]
        self.assertEqual(len(blocks),45)
        self.assertTrue(all(len(b)==3840 for b in blocks))
        self.assertTrue(any(any(b) for b in blocks))
        self.assertTrue(all(len(x)==160 for x in [p async for p in encode_blocks(notes())]))

    async def test_pcm_target(self):
        for v,n in [(1,44100*4),(2,48000*8)]:
            reader=asyncio.StreamReader()
            reader.feed_data(bytes(n))
            reader.feed_eof()
            blocks=[x async for x in pcm_blocks(reader,v)]
            self.assertTrue(blocks)
            self.assertEqual({len(b) for b in blocks},{3840})

    async def exercise(self, states,fail=False):
        trace=[]
        active=set()
        finish=asyncio.Event()
        async def data():
            while not finish.is_set():
                yield bytes(3840)
                await asyncio.sleep(.002)
        async def output(name,stream):
            self.assertFalse(active)
            active.add(name)
            trace.append(name)
            try:
                if fail:
                    raise TVError('AAudio failed')
                async for _ in stream:
                    pass
            finally:
                active.remove(name)
        async def power():
            if states:
                return states.pop(0)
            finish.set()
            return 'unknown'
        tv=AsyncMock()
        tv.power=power
        tv.play=lambda stream,cb:output('tv',stream)
        try:
            await asyncio.wait_for(route_burst(tv,data(),lambda stream:output('direct',stream),
                                               lambda n:None,lambda m:None,.02),1.5)
        finally:
            self.assertFalse(active)
        return trace

    async def test_switch(self):
        self.assertEqual(await self.exercise(['tv','tv','sleep','sleep','sleep','tv']),
                         ['tv','direct','tv'])

    async def test_loss_is_not_sleep(self):
        self.assertEqual(await self.exercise(['tv','unknown','sleep','unknown','tv']),['tv','tv'])
        self.assertEqual(await self.exercise(['unknown','unknown']),[])

    async def test_failure_does_not_take_over(self):
        with self.assertRaises(TVError):
            await self.exercise(['tv'],fail=True)
