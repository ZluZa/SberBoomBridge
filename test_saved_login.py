"""Simulated login, refresh and Keychain. No live credentials, devices or network."""
import json
import unittest
from unittest.mock import patch, AsyncMock

from aiohttp.test_utils import TestClient, TestServer

from bridge import Bridge, application, HOST, URL, InvalidGrant
from aiosber.auth.tokens import SberIdTokens


class LoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.b = Bridge()
        self.vault = {}
        self.item = self.enterContext(patch('saved_login.item', side_effect=self.keychain))
        self.enterContext(patch('bridge.with_cache', return_value=([], [])))
        self.enterContext(patch('bridge.SslContextProvider')).return_value.get = AsyncMock(return_value=True)
        self.enterContext(patch('bridge.httpx.AsyncClient', return_value=AsyncMock()))
        self.backend = AsyncMock()
        self.backend.async_devices.return_value = []
        self.enterContext(patch('bridge.SberCastBackend', return_value=self.backend))
        self.renew = self.enterContext(patch('bridge.refresh_sberid_tokens',
                                            return_value=SberIdTokens('access-new','refresh-new')))
        self.enterContext(patch('bridge.exchange_code_for_tokens',
                                return_value=SberIdTokens('access-old','refresh-old')))
        self.enterContext(patch('bridge.authorize', side_effect=lambda params:
                                'companionapp://host?state='+params.state+'&code=demo'))
        self.headers = {'Host':HOST, 'Origin':URL, 'X-Bridge':'local'}

    async def keychain(self, action, account, data=None):
        self.assertEqual(account, 'sber-id')
        if action == 'save':
            self.vault[account] = data
        elif action == 'load':
            return self.vault.get(account)
        elif action == 'delete':
            self.vault.pop(account, None)

    async def test_native_then_restore_and_logout(self):
        async with TestClient(TestServer(application(self.b))) as client:
            response = await client.post('/do/native', headers={**self.headers,'X-Remember':'yes'})
            self.assertEqual(response.status, 200)
            await self.b.task
            self.assertTrue(self.b.state()['signed'])
            self.assertTrue(self.b.state()['loginSaved'])
        self.assertIsNone(self.b.login_store.token)
        self.assertEqual(self.vault, {'sber-id':b'refresh-old'})
        next_bridge = Bridge()
        async with TestClient(TestServer(application(next_bridge))) as client:
            await next_bridge.restore_login()
            self.assertTrue(next_bridge.state()['signed'])
            self.assertEqual(self.vault, {'sber-id':b'refresh-new'})
            self.assertNotIn('refresh-new', json.dumps(next_bridge.state()))
            self.assertNotIn('access-new', json.dumps(next_bridge.state()))
            response = await client.post('/do/logout', headers=self.headers)
            self.assertFalse((await response.json())['loginSaved'])
            self.assertFalse(self.vault)

    async def test_opt_in_and_disable_while_signed_in(self):
        async with TestClient(TestServer(application(self.b))) as client:
            await self.b.native_login()
            self.item.assert_not_awaited()
            for action, expected in [('remember',True), ('forgetLogin',False)]:
                response = await client.post('/do/'+action,headers=self.headers)
                state = await response.json()
                self.assertTrue(state['signed'])
                self.assertEqual(state['loginSaved'],expected)
            await self.b.login_store.refreshed(SberIdTokens('access','refresh-other'))
            self.assertFalse(self.vault)

    async def test_browser_and_refresh_callback(self):
        async with TestClient(TestServer(application(self.b))) as client:
            await client.post('/do/begin',headers=self.headers)
            redirect = 'companionapp://host?state='+self.b.pkce.state+'&code=demo'
            response = await client.post('/do/login',data=redirect,headers={**self.headers,'X-Remember':'yes'})
            self.assertTrue((await response.json())['loginSaved'])
            await self.b.login_store.refreshed(SberIdTokens('access','refresh-other'))
            self.assertEqual(self.vault['sber-id'],b'refresh-other')

    async def test_offline_then_revoked(self):
        self.vault['sber-id'] = b'old'
        self.renew.side_effect = TimeoutError()
        await self.b.restore_login()
        self.assertEqual(self.vault['sber-id'],b'old')
        self.assertFalse(self.b.state()['signed'])
        self.renew.side_effect = InvalidGrant('never shown')
        await self.b.restore_login()
        self.assertFalse(self.vault)
        self.assertNotIn('never shown',str(self.b.state()))

    async def test_rotation_before_device_failure(self):
        self.vault['sber-id'] = b'old'
        self.backend.async_devices.side_effect = TimeoutError()
        await self.b.restore_login()
        self.assertEqual(self.vault['sber-id'],b'refresh-new')
        self.assertFalse(self.b.state()['signed'])

    async def test_refresh_without_replacement(self):
        self.vault['sber-id'] = b'old'
        self.renew.return_value = SberIdTokens('new')
        await self.b.restore_login()
        self.assertTrue(self.b.state()['signed'])
        self.assertEqual(self.b.login_store.token,'old')
        await self.b.close()

    async def test_denied_keychain(self):
        self.item.side_effect = PermissionError('private')
        await self.b.native_login(True)
        self.assertTrue(self.b.state()['signed'])
        self.assertFalse(self.b.state()['loginSaved'])
        self.assertIn('Связке ключей',self.b.state()['loginWarning'])
        self.assertNotIn('private',str(self.b.state()))
        await self.b.close()
