"""Private per-process transport for Shairport's AirPlay 2 media commands."""
import asyncio
import contextlib
import secrets
import socket
import struct

_COMMANDS = {'toggle':2, 'next':4, 'previous':5}


class AirPlaySender:
    def __init__(self):
        self.socket, self.child = socket.socketpair(type=socket.SOCK_DGRAM)
        self.socket.setblocking(False)
        self.lock = asyncio.Lock()
        self.sending = False
        self.session = self.seq = 0
        self.id = ''

    async def exchange(self, operation, expected):
        self.seq = (self.seq + 1) & 0xffffffff
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(1 if operation == 99 else 4):
            await loop.sock_sendall(self.socket, struct.pack('=III',self.seq,operation,expected))
            while True:
                data = await loop.sock_recv(self.socket,8)
                if len(data)!=8:
                    raise ConnectionError()
                serial, value = struct.unpack('=II',data)
                if serial == self.seq:
                    return value

    async def watch(self):
        while True:
            async with self.lock:
                try:
                    current = await self.exchange(99,0)
                except OSError:
                    current = 0
                if current != self.session:
                    self.session = current
                    self.id = secrets.token_hex(8) if current else ''
            await asyncio.sleep(.8)

    async def send(self, action, sender_id):
        if not isinstance(action,str) or action not in _COMMANDS or self.sending:
            return False
        # A monitor poll may be in flight on slower devices. Wait for its reply,
        # recheck the session, and never enqueue a second playback command.
        self.sending = True
        try:
            async with self.lock:
                if not self.session or sender_id != self.id:
                    return False
                try:
                    return await self.exchange(_COMMANDS[action],self.session) == self.session
                except OSError:
                    return False
        finally:
            self.sending = False

    @contextlib.asynccontextmanager
    async def monitor(self):
        self.child.close()
        job = asyncio.create_task(self.watch())
        try:
            yield
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            self.id = ''
            self.session = 0
