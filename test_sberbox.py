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

    def test_home_scope(self):
        from android.lan import allowed, home_interface
        for bad in ('0.0.0.0/0', '127.0.0.1/24', '8.8.8.8/24', '172.32.0.1/24',
                    '10.0.0.1/8', '10.0.0.0/24', '10.0.0.255/24', '::1/128'):
            with self.assertRaises(ValueError):
                home_interface(bad)
        iface = home_interface('10.0.0.10/24')
        self.assertTrue(allowed(iface, '10.0.0.20'))
        for remote in (None, '10.0.1.20', '127.0.0.1', '10.0.0.255', '::1'):
            self.assertFalse(allowed(iface, remote))

    async def test_home_tls(self):
        from android.lan import home_interface, configure, tls_context
        import ssl
        import tempfile
        from pathlib import Path
        iface = home_interface('10.0.0.10/24')
        host = f'{iface.ip}:15183'
        headers = dict(self.headers, Host=host, Origin='https://' + host)
        app = make_app(hashlib.sha256(base64.b64decode(
            headers['Authorization'].split()[1])[7:]).hexdigest(), lan=iface)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(str(iface), root)
            path = root / ('tls-' + str(iface.ip))
            cert = (path/'cert.pem').read_bytes()
            configure(str(iface), root)
            self.assertEqual((path/'cert.pem').read_bytes(), cert)
            client_ctx = ssl.create_default_context(cafile=str(path/'cert.pem'))
            client_ctx.check_hostname = False  # The test binds loopback, not the home IP.
            server = TestServer(app)
            async with TestClient(server) as client:
                self.assertEqual((await client.get('/',headers=headers)).status,403)
                from aiohttp import web
                site = web.TCPSite(server.runner, '127.0.0.1', 0, ssl_context=tls_context(path))
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                url = f'https://127.0.0.1:{port}'
                async def request(h):
                    async with client.session.post(url+'/do/scan', headers=h, ssl=client_ctx) as r:
                        return r.status
                self.assertEqual(await request(headers),403)
                with patch('sberbox.allowed',return_value=True):
                    self.assertEqual(await request({'Host':host}),401)
                    self.assertEqual(await request(dict(headers,Host=HOST)),403)
                    self.assertEqual(await request(dict(headers,Origin='http://' + host)),403)
                    self.assertEqual(await request(headers),200)
                    blocked=await client.session.post(url+'/chatgpt',headers=headers,
                        json={'action':'begin'},ssl=client_ctx)
                    self.assertEqual(blocked.status,400)
                    rejected=await client.session.get(url+'/auth/callback',headers=headers,ssl=client_ctx)
                    self.assertEqual(rejected.status,404)
            from salute_skill import panel_options
            with patch('salute_skill.sys.stdin.isatty',return_value=True), \
                    patch('salute_skill.getpass.getpass',return_value='demo'):
                opts=panel_options(root)
            self.assertEqual(opts['base_url'], 'https://' + host)
            self.assertEqual(opts['headers']['Origin'], opts['base_url'])
            self.assertTrue(opts['verify'].check_hostname)
            self.assertEqual(opts['auth'],('bridge','demo'))
            configure('off',root)
            self.assertFalse((root/'lan.conf').exists())
