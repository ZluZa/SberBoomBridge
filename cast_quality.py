"""AirPlay output timing and packet size for the pinned SberCast client.

The standard path continues to use the upstream 20 ms session unchanged.
All profiles keep 160 bytes of Opus per datagram, including during silence.
"""
import asyncio
import json
import struct
import time
from dataclasses import dataclass

from receiver import AIRPLAY_FRAME_MS
from aiosber.sbercast import CastCounters, CastProtocolError, SberCastSession, StarPtpClock, wire


@dataclass(frozen=True)
class Timing:
    probe_ms: int
    lead_ms: int
    warmup_ms: int


# The post-ACK warm-up is inside the scheduled start window.
TIMINGS = {
    'stable': Timing(250, 910, 500),
    'fast': Timing(50, 500, 250),
    'minimum': Timing(25, 230, 100),
}


class StartupClock(StarPtpClock):
    """Speed up the initial three samples only, then resume normal polling."""

    async def async_acquire(self, host):
        try:
            return await super().async_acquire(host)
        finally:
            self._interval = TIMINGS['stable'].probe_ms / 1000


def _encode(fields):
    return b''.join(wire.field(k,v) for k,v in fields.items())


def playback_start(command,frame_ms,advance_ms):
    # Keep upstream identities, negotiated UDP port, timing and clock offsets.
    # Only the Start submessage contains the stream format.
    msg = wire.fields(command)
    if 4 not in msg:
        return command
    start = wire.fields(msg[4])
    start[2] -= advance_ms
    settings = json.loads(start[1])
    if settings['sampleRate'] != 48000 or settings['udpSettings']['opusFrameSizeMs'] != 20:
        raise CastProtocolError('Unexpected SberCast profile')
    settings['udpSettings']['opusFrameSizeMs'] = frame_ms
    start[1] = json.dumps(settings,separators=(',',':')).encode()
    msg[4] = _encode(start)
    return _encode(msg)


class AirPlaySession(SberCastSession):
    """Keep upstream authorization, ACKs, clock, keepalives and Stop handling."""

    def __init__(self,*args,bitrate,latency,**kwargs):
        self.timing = TIMINGS[latency]
        self.advance_ms = TIMINGS['stable'].lead_ms - self.timing.lead_ms
        if latency != 'stable' and 'clock' not in kwargs:
            kwargs['clock'] = StartupClock(probe_interval=self.timing.probe_ms / 1000)
        super().__init__(*args,**kwargs)
        self.frame_ms = AIRPLAY_FRAME_MS[bitrate]

    async def _exchange(self,ws,payload,timeout,*,command_field=160):
        if command_field == 160:
            payload = playback_start(payload,self.frame_ms,self.advance_ms)
        await super()._exchange(ws,payload,timeout,command_field=command_field)

    async def _send(self,frames,udp,lease,start_time,on_progress):
        # Upstream passes the original deadline. Drain against the same
        # adjusted deadline sent to the speaker in Start.
        start_time -= self.advance_ms / 1000
        await asyncio.sleep(self.timing.warmup_ms / 1000)
        base = time.monotonic()
        samples = self.frame_ms * 48
        interval = self.frame_ms / 1000
        async for frame in frames:
            if len(frame) != 160:
                raise CastProtocolError('Expected 160-byte Opus frame')
            index = self.counters.frames_sent
            packet = struct.pack('<II',index & 0xffffffff,(index*samples) & 0xffffffff) + frame
            await asyncio.sleep(max(0,base + index*interval - time.monotonic()))
            _ = lease.running_estimate
            await udp.async_send(packet)
            self._counters = CastCounters(index+1,(index+1)*len(packet))
            if on_progress is not None:
                on_progress(index+1)
        if self.counters.frames_sent:
            await asyncio.sleep(max(0,start_time + self.counters.frames_sent*interval - time.monotonic()))
