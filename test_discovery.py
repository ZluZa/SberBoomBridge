import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from zeroconf import DNSAddress, DNSOutgoing, DNSPointer, DNSService, DNSText
from speakers import GROUP, SERVICE, Speaker, discover, parse_reply, with_cache, recent

IP = '10.254.253.8'
SOURCE = (IP, 5353)


def packet(kind='sberboom', suffix='123', ip=IP, port=20000, ttl=10, raw=None):
    service = 'sberboom_123.' + SERVICE
    host = 'speaker.local.'
    values = ('type=' + kind, 'id=' + suffix, 'name=SberBoom main', 'v=0.0.1')
    if raw is None:
        raw = b''.join(bytes([len(s)]) + s.encode() for s in values)
    data = DNSOutgoing(0x8400)
    for row in (DNSPointer(SERVICE,12,1,ttl,service), DNSText(service,16,1,ttl,raw),
                DNSService(service,33,1,ttl,0,0,port,host),
                DNSAddress(host,1,1,ttl,socket.inet_aton(ip))):
        data.add_answer_at_time(row,0)
    return data.packets()[0]


class Discovery(unittest.IsolatedAsyncioTestCase):
    def test_dns_sd(self):
        found = parse_reply(packet(), SOURCE, 'direct')
        self.assertEqual(found, Speaker('SberBoom main','0.0.1','sberboom_123',IP))
        self.assertEqual(found.via, 'direct')
        for data in (packet('tv'), packet('sberboom_mini'), packet(suffix='124'),
                     packet(port=80), packet(ip='10.254.253.9'), packet(ttl=0),
                     packet(raw=b'\xffbroken'), packet()[:30], b''):
            self.assertIsNone(parse_reply(data, SOURCE, 'direct'))
        self.assertIsNone(parse_reply(packet(), (IP, 123), 'direct'))

    async def test_merge_and_deduplicate(self):
        a = Speaker('Room A','1','sberboom_aaa','10.254.253.5','multicast')
        b = Speaker('Room B','1','sberboom_bbb',IP,'direct')

        async def replies(host, seconds):
            self.assertIn(host, (GROUP, IP))
            return [a if host == GROUP else b]

        with patch('speakers.query_staros',side_effect=replies),patch('speakers.bonjour',return_value=[a]):
            self.assertEqual(await discover(.01,addresses=[IP]),[a,b])

    async def test_only_renew_verified_announcements(self):
        speaker = parse_reply(packet(), SOURCE, 'direct')
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'speakers.json'
            with patch('speakers.discover',side_effect=[[speaker],[],[]]) as find:
                self.assertEqual(await with_cache(cache=path,hints=[IP]),([speaker],[]))
                before = path.read_bytes()
                self.assertEqual(await with_cache(cache=path),([],[speaker]))
                find.assert_awaited_with(addresses={IP})
                self.assertEqual(path.read_bytes(), before)
                data = json.loads(before)
                data[0]['seen'] = 1
                path.write_text(json.dumps(data))
                self.assertEqual(await with_cache(cache=path),([],[]))
                find.assert_awaited_with(addresses=set())
                self.assertFalse(recent(path))

    async def test_bonjour_failure(self):
        speaker = parse_reply(packet(), SOURCE, 'multicast')
        with patch('speakers.query_staros',return_value=[speaker]),patch('speakers.bonjour',side_effect=OSError):
            self.assertEqual(await discover(.01), [speaker])
