"""Discover only full-size SberBoom units via DNS-SD on the home network."""
import asyncio
import ipaddress
import re
import shlex
import socket
from dataclasses import dataclass, field, asdict
import json
import os
from pathlib import Path
import tempfile
import time

from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, DNSService, DNSPointer, DNSText, DNSAddress

SERVICE = '_staros._tcp.local.'
GROUP = '224.0.0.251'
CACHE = Path(__file__).resolve().parent / '.local' / 'speakers.json'
MAX_AGE = 24 * 3600


@dataclass(frozen=True)
class Speaker:
    name: str
    firmware: str
    identity: str = field(repr=False)
    ip: str = field(repr=False)
    via: str = field(default='bonjour', compare=False)


def records(data):
    hosts, props = {}, {}
    for line in data.splitlines():
        parts = line.split(None, 2)
        if len(parts) != 3:
            continue
        service, kind, value = parts
        m = re.fullmatch(r'(sberboom_[a-zA-Z0-9-]+)\._staros\._tcp(?:\.local)?\.?', service)
        if not m:
            continue
        key = m[1]
        if kind == 'SRV':
            fields = value.split()
            if len(fields) >= 4 and fields[2] == '20000' and re.fullmatch(
                    r'[a-zA-Z0-9-]+\.local\.', fields[3]):
                hosts[key] = fields[3]
        if kind == 'TXT':
            try:
                props[key] = dict(pair.split('=', 1) for pair in shlex.split(value) if '=' in pair)
            except ValueError:
                continue
    for key, host in hosts.items():
        p = props.get(key, {})
        if p.get('type') == 'sberboom' and key == 'sberboom_' + p.get('id', ''):
            yield key, host, p


async def bonjour(seconds):
    proc = await asyncio.create_subprocess_exec('/usr/bin/dns-sd', '-Z', '_staros._tcp',
                                                'local.', stdout=asyncio.subprocess.PIPE)
    try:
        await asyncio.sleep(seconds)
    finally:
        if proc.returncode is None:
            proc.terminate()
        raw, _ = await proc.communicate()

    async def resolve(key, host, p):
        try:
            async with asyncio.timeout(3):
                addr = await asyncio.get_running_loop().getaddrinfo(host, 20000, family=socket.AF_INET)
        except (OSError, TimeoutError):
            return
        for item in addr:
            try:
                ip = private_address(item[4][0])
            except ValueError:
                continue
            return Speaker(p.get('name') or 'SberBoom', p.get('v') or '?', key, ip)

    found = await asyncio.gather(*(resolve(*r) for r in records(raw.decode(errors='replace'))))
    return sorted(filter(None, found), key=lambda s: s.name)


def private_address(value):
    if not isinstance(value, str):
        raise ValueError('IPv4 string required')
    ip = ipaddress.IPv4Address(value)
    if not any(ip in ipaddress.ip_network(net) for net in ('192.168.0.0/16','10.0.0.0/8','172.16.0.0/12')):
        raise ValueError('private IPv4 required')
    return str(ip)


async def responds(speaker):
    """Check only the advertised SberCast service. The address is not proof of identity."""
    try:
        async with asyncio.timeout(1.5):
            _, writer = await asyncio.open_connection(private_address(speaker.ip), 20000)
            writer.close()
            await writer.wait_closed()
        return True
    except (OSError, ValueError):
        return False


def txt_fields(raw):
    """DNS-SD TXT strings have an octet length prefix, including names with spaces."""
    props = {}
    while raw:
        n = raw[0]
        if n >= len(raw):
            return {}
        key, sep, value = raw[1:1+n].partition(b'=')
        raw = raw[n+1:]
        if sep:
            if key in props:
                return {}
            props[key] = value
    return props


def parse_reply(raw, source, via):
    """Require a coherent PTR/SRV/TXT/A bundle from the speaker's own address."""
    ip, port = source
    if port != 5353:
        return None
    try:
        private_address(ip)
    except ValueError:
        return None
    msg = DNSIncoming(raw)
    if not msg.valid or msg.is_query() or msg.truncated or msg.flags & 15:
        return None
    rows = [r for r in msg.answers() if r.ttl > 0]
    for ptr in rows:
        if not isinstance(ptr, DNSPointer) or ptr.name != SERVICE:
            continue
        key, _, suffix = ptr.alias.partition('.')
        if suffix != SERVICE or not re.fullmatch('sberboom_[A-Za-z0-9-]+', key):
            continue
        srv = next((r for r in rows if isinstance(r, DNSService) and r.name == ptr.alias), None)
        txt = next((r for r in rows if isinstance(r, DNSText) and r.name == ptr.alias), None)
        if not srv or not txt or srv.port != 20000 or not srv.server.endswith('.local.'):
            continue
        if not any(isinstance(r, DNSAddress) and r.name == srv.server and
                   r.address == socket.inet_aton(ip) for r in rows):
            continue
        props = txt_fields(txt.text)
        if props.get(b'type') != b'sberboom' or props.get(b'id') != key.removeprefix('sberboom_').encode():
            continue
        name = props.get(b'name', b'').decode(errors='replace') or 'SberBoom'
        version = props.get(b'v', b'').decode(errors='replace') or '?'
        return Speaker(name, version, key, ip, via)
    return None


async def query_staros(host, seconds):
    """Request replies on a temporary port, independent of the macOS Bonjour browser."""
    group = host == GROUP
    if not group:
        private_address(host)
    loop = asyncio.get_running_loop()
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 255)
        if not group:
            sock.connect((host, 5353))
        # Request a unicast response (QU) and also allow plain IN. Stop retries
        # on the first valid targeted response, even if it is the first attempt.
        classes = (0x8001, 1) if group else (1, 0x8001, 1, 0x8001)
        for qclass in classes:
            query = DNSOutgoing(0)
            query.add_question(DNSQuestion(SERVICE, 12, qclass))
            data = query.packets()[0]
            if group:
                await loop.sock_sendto(sock, data, (host, 5353))
            else:
                await loop.sock_sendall(sock, data)
            try:
                async with asyncio.timeout(seconds / len(classes)):
                    for _ in range(64):
                        raw, source = await loop.sock_recvfrom(sock, 9000)
                        speaker = parse_reply(raw, source, 'multicast' if group else 'direct')
                        if speaker:
                            found[speaker.identity] = speaker
                            if not group:
                                return [speaker]
            except TimeoutError:
                pass
    return list(found.values())


async def discover(seconds=4, *, addresses=()):
    """No subnet sweep. Only retry specific recent or explicitly supplied speaker IPs."""
    async def attempt(call):
        try:
            return await call
        except OSError:
            return []

    # Give the multicast query a head start. Retry remembered devices on
    # their own sockets, even when macOS returns an empty service list.
    async def targeted():
        if not addresses:
            return []
        await asyncio.sleep(seconds * .15)
        replies = await asyncio.gather(*(attempt(query_staros(ip, seconds * .85))
                                         for ip in sorted(set(addresses))[:16]))
        return [s for reply in replies for s in reply]

    system, group, direct = await asyncio.gather(
        attempt(bonjour(seconds)), attempt(query_staros(GROUP, seconds)), targeted())
    unique = {s.identity:s for s in system + direct + group}
    return sorted(unique.values(), key=lambda s: (s.name, s.identity))


def recent(cache):
    known = {}
    try:
        items = json.loads(cache.read_text())
    except (OSError, ValueError):
        return known
    if not isinstance(items, list):
        return known
    for item in items:
        try:
            s = Speaker(**item['speaker'])
            private_address(s.ip)
            if (re.fullmatch('sberboom_[a-zA-Z0-9-]+', s.identity)
                    and 0 <= time.time() - item['seen'] < MAX_AGE):
                known[s.identity] = item
        except (ValueError, KeyError, TypeError):
            continue
    return known


async def with_cache(*, hints=(), cache=CACHE, retry_missing=False):
    """Refresh only on a DNS-SD match. A bare TCP connection never renews an entry."""
    known = recent(cache)
    addresses = {s['speaker']['ip'] for s in known.values()}
    addresses.update(private_address(ip) for ip in hints)
    fresh = await discover(addresses=addresses)
    # Android sometimes drops a full cycle of DNS-SD replies. Retry only
    # previously known or manually supplied peers, without another multicast.
    if retry_missing:
        missing = sorted(addresses - {s.ip for s in fresh})[:16]
        if missing:
            results = await asyncio.gather(*(query_staros(ip, 2) for ip in missing),
                                           return_exceptions=True)
            unique = {s.identity: s for s in fresh}
            for replies in results:
                if isinstance(replies, list):
                    for speaker in replies:
                        unique.setdefault(speaker.identity, speaker)
            fresh = list(unique.values())
    live = {s.identity for s in fresh}
    if fresh:
        for s in fresh:
            details = asdict(s)
            details.pop('via')
            known[s.identity] = dict(seen=time.time(), speaker=details)
        with tempfile.NamedTemporaryFile('w', dir=cache.parent, delete=False) as f:
            json.dump(list(known.values()), f)
        os.replace(f.name, cache)
    fallback = [Speaker(**r['speaker']) for k, r in known.items() if k not in live]
    return fresh, fallback


if __name__ == '__main__':
    print(asyncio.run(discover()))
