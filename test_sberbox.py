"""Loopback-only tests. No credentials or speaker packets."""
import base64
import hashlib
import secrets
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from bridge import Bridge
from sberbox import HOST, make_app
from test_remote import ROOMS


class SberBoxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        token = secrets.token_bytes(24)
        self.lookup = self.enterContext(patch('bridge.with_cache', return_value=(ROOMS, [])))
        auth = base64.b64encode(b'bridge:' + token).decode()
        self.headers = {'Host': HOST, 'Authorization': 'Basic ' + auth,
                        'Origin': 'http://' + HOST, 'X-Bridge': 'local'}
        self.client = TestClient(TestServer(make_app(hashlib.sha256(token).hexdigest())))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_access(self):
        for path in ('/', '/state', '/panel.js'):
            response = await self.client.get(path, headers={'Host': HOST})
            self.assertEqual(response.status, 401)
        for header in ('Basic invalid', 'Bearer missing', 'Basic Og=='):
            response = await self.client.get('/state', headers={**self.headers, 'Authorization':header})
            self.assertEqual(response.status, 401)
        data = await (await self.client.get('/state', headers=self.headers)).json()
        self.assertTrue(data['sberbox'])
        self.assertFalse(data['signed'])
        self.assertEqual(len(data['devices']), 2)
        for bad in ({'Origin':'http://example.org'}, {'Host':'example.org'}, {'X-Bridge':''}):
            response = await self.client.post('/do/scan', headers={**self.headers, **bad})
            self.assertEqual(response.status, 403)

    async def test_block_incompatible_routes(self):
        for action in ('test','air1','air2','file','spotify','native','remember','restoreLogin','input','tvtest'):
            response = await self.client.post('/do/' + action, headers=self.headers)
            self.assertEqual(response.status, 400, action)
        headers = {**self.headers, 'X-Speaker': Bridge.key(ROOMS[0])}
        with patch('lan_remote.keychain') as keychain:
            for action, expected in [('restore',400),('save',400),('forget',200)]:
                response = await self.client.post('/remote', headers=headers,
                    json={'action': action, 'confirmed': True, 'remember': True})
                self.assertEqual(response.status, expected)
            keychain.assert_not_called()

    async def test_targeted_discovery(self):
        for ip, status in [('127.0.0.1',400), ('example.org',400), (ROOMS[0].ip,200)]:
            response = await self.client.post('/do/discover', headers=self.headers,json={'ip':ip})
            self.assertEqual(response.status, status)
        self.lookup.assert_awaited_with(hints=[ROOMS[0].ip], retry_missing=True)
        self.lookup.return_value = ([], ROOMS)
        with patch('bridge.responds',return_value=True):
            response = await self.client.post('/do/discover',headers=self.headers,json={'ip':ROOMS[0].ip})
            self.assertEqual(response.status,400)

    async def test_only_missing_speaker_retried(self):
        import tempfile
        from pathlib import Path
        from speakers import with_cache
        with tempfile.TemporaryDirectory() as root, patch('speakers.discover',return_value=[ROOMS[0]]), \
                patch('speakers.query_staros',return_value=[ROOMS[1]]) as query:
            fresh, cached = await with_cache(cache=Path(root)/'cache', hints=[s.ip for s in ROOMS],
                                             retry_missing=True)
            query.assert_awaited_once_with(ROOMS[1].ip, 2)
            self.assertEqual(fresh,ROOMS)
            self.assertEqual(cached,[])
