"""Loopback AirPlay test. The sender only addresses 127.0.0.1. No speaker involved."""
import asyncio
import sys
import tempfile
from pathlib import Path


async def sender():
    import ipaddress
    import pyatv
    from pyatv.const import Protocol
    from pyatv.conf import AppleTV, ManualService
    from pyatv.storage.memory_storage import MemoryStorage
    from pyatv.settings import AirPlayVersion
    config = AppleTV(ipaddress.IPv4Address('127.0.0.1'), 'Loopback')
    config.add_service(ManualService('local',Protocol.RAOP,7125,{'cn':'0,1','et':'0,1'}))
    storage = MemoryStorage()
    settings = await storage.get_settings(config)
    settings.protocols.raop.protocol_version = AirPlayVersion.V1
    atv = await pyatv.connect(config, asyncio.get_running_loop(), storage=storage)
    try:
        await atv.stream.stream_file(sys.argv[1])
    finally:
        await asyncio.gather(*atv.close())


async def simulated_hybrid(reader):
    """Use a real AirPlay sender but mock both destinations, including TV power."""
    from receiver import pcm_blocks, encode_blocks
    from tv_audio import route_burst
    from types import SimpleNamespace
    from collections import Counter
    states=iter(['tv','tv','sleep','sleep','sleep','tv','unknown','tv'])
    modes=[]
    counts=Counter()
    async def power():
        return next(states,'tv')
    async def android(blocks,progress):
        async for block in blocks:
            assert len(block)==3840
            counts['pcm']+=1
    async def speaker(blocks):
        async for packet in encode_blocks(blocks):
            assert len(packet)==160
            counts['opus']+=1
    await route_burst(SimpleNamespace(power=power,play=android),pcm_blocks(reader,1),
                      speaker,lambda n:None,modes.append,interval=.25)
    print('Hybrid simulation:',modes,dict(counts))
    assert counts['pcm'] and counts['opus'] and 'pause' in modes


async def check():
    from receiver import receive, packets
    import wave, math, struct
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / 'tone.wav')
        with wave.open(path,'wb') as f:
            f.setparams((2,2,44100,0,'NONE',''))
            f.writeframes(b''.join(struct.pack('<hh',v,v) for i in range(88200)
                                   for v in [round(3000*math.sin(2*math.pi*i/100))]))
        async with receive(1) as (reader,_):
            p = await asyncio.create_subprocess_exec('.local/sender/bin/python',__file__,path)
            try:
                async with asyncio.timeout(16):
                    if '--hybrid' in sys.argv:
                        await simulated_hybrid(reader)
                        assert await p.wait()==0
                        return
                    encoded = [x async for x in packets(reader,1)]
                    rc = await p.wait()
                    print('Exit',rc,'packets',len(encoded),'unique',len(set(encoded)))
                    assert rc==0 and len(encoded)>80 and len(set(encoded))>10
            finally:
                if p.returncode is None:
                    p.terminate()
                    await p.wait()


if __name__ == '__main__':
    asyncio.run(sender() if len(sys.argv)>1 and sys.argv[1]!='--hybrid' else check())
