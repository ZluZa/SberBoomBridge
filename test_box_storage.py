"""Simulated Sber ID and speakers. No real credentials or LAN."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from aiohttp.test_utils import TestClient, TestServer

from android.vault import Vault
from bridge import Bridge, InvalidGrant
from aiosber.auth.tokens import SberIdTokens
from sberbox import HOST, make_app
from test_remote import Peer, ROOMS, eventually


class BoxStorageTests(unittest.IsolatedAsyncioTestCase):
    def test_clean_server_import(self):
        subprocess.run([sys.executable, '-B', '-c', 'import sberbox'],
                       cwd=Path(__file__).resolve().parent, check=True, timeout=60)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'private'
        self.scan = self.enterContext(patch('bridge.with_cache', return_value=(ROOMS, [])))
        self.enterContext(patch('bridge.SslContextProvider')).return_value.get = AsyncMock(return_value=True)
        self.enterContext(patch('bridge.httpx.AsyncClient', return_value=AsyncMock()))
        self.backend = AsyncMock()
        self.backend.async_devices.return_value = []
        self.enterContext(patch('bridge.SberCastBackend', return_value=self.backend))
        self.renew = self.enterContext(patch('bridge.refresh_sberid_tokens',
                                            return_value=SberIdTokens('second-access','second-refresh')))
        self.enterContext(patch('bridge.exchange_code_for_tokens',
                                return_value=SberIdTokens('initial-access','initial-refresh')))
        self.ws = self.enterContext(patch('lan_remote.websockets.connect', new_callable=AsyncMock))
        self.mac = self.enterContext(patch('lan_remote.item', new_callable=AsyncMock))
        self.login_mac = self.enterContext(patch('saved_login.item', new_callable=AsyncMock))
        self.h = {'Host': HOST, 'Authorization':'Basic '+base64.b64encode(b'bridge:demo').decode(),
                  'X-Bridge':'local', 'Origin':'http://'+HOST}

    def tearDown(self):
        self.mac.assert_not_called()
        self.login_mac.assert_not_called()

    async def boot(self):
        self.v = Vault(self.root)
        self.b = Bridge(vault=self.v)
        app = make_app(hashlib.sha256(b'demo').hexdigest(),bridge=self.b)
        self.c = TestClient(TestServer(app))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)
        self.b.restore_enabled = True
        self.b.resume_saved()
        if self.b.task:
            await self.b.task

    async def remote(self, i, action):
        key = self.b.key(ROOMS[i])
        response = await self.c.post('/remote', headers={**self.h,'X-Speaker':key},
                                     json={'action':action, 'confirmed': True})
        self.assertEqual(response.status,200)
        return key

    async def sign_in(self, remember=True):
        await self.c.post('/do/begin',headers=self.h)
        headers = dict(self.h)
        if remember:
            headers['X-Remember']='yes'
        reply = await self.c.post('/do/login', headers=headers,
            data='companionapp://host?state='+self.b.pkce.state+'&code=demo')
        state = await reply.json()
        self.assertTrue(state['boxStorage'])
        self.assertEqual(state['loginSaved'],remember)
        self.assertNotIn('initial-refresh',json.dumps(state))

    async def test_login_rotation_and_logout(self):
        await self.boot()
        await self.sign_in()
        await self.c.close()
        await self.boot()
        self.renew.assert_awaited_once()
        self.assertEqual(self.renew.await_args.args[1],'initial-refresh')
        self.assertTrue(self.b.state()['signed'])
        self.assertEqual(await self.v.item('load','sber-id'),b'second-refresh')
        self.assertNotIn('second-refresh',json.dumps(self.b.state()))
        await self.c.post('/do/logout',headers=self.h)
        self.assertFalse(self.v.has('sber-id'))
        await self.c.close()
        await self.boot()
        self.assertFalse(self.b.state()['signed'])
        self.renew.assert_awaited_once()

    async def test_login_choice_and_offline(self):
        await self.boot()
        await self.sign_in(False)
        self.assertFalse(self.v.has('sber-id'))
        self.assertEqual((await self.c.post('/do/remember',headers=self.h)).status,200)
        await self.c.close()
        self.renew.side_effect=TimeoutError()
        await self.boot()
        self.assertTrue(self.v.has('sber-id'))
        self.b.resume_saved()
        self.renew.assert_awaited_once()
        self.b.login_retry=0
        self.renew.side_effect=InvalidGrant('hidden')
        self.b.resume_saved()
        await self.b.task
        self.assertFalse(self.v.has('sber-id'))
        self.assertNotIn('hidden',json.dumps(self.b.state()))

    async def test_two_rooms_restart_without_pairing_and_forget(self):
        await self.boot()
        self.ws.assert_not_called()
        keys=[]
        for i in range(2):
            self.ws.return_value=Peer(i)
            key=await self.remote(i,'pair')
            keys.append(key)
            await eventually(lambda:self.v.has(key))
            self.assertNotIn(self.ws.return_value.token,self.v.path(key).read_bytes())
        await self.c.close()
        peers=[Peer(i,confirm=False) for i in range(2)]
        # Concurrent TCP connections can finish in either order. Route by destination.
        routes={f'wss://{room.ip}:20000/':peer for room,peer in zip(ROOMS,peers)}
        self.ws.side_effect=lambda url,**kwargs:routes[url]
        await self.boot()
        await eventually(lambda:all(self.b.remotes.items[k].ready for k in keys))
        for peer in peers:
            self.assertNotIn(4,peer.actions)
        await self.remote(0,'forget')
        await self.remote(1,'disconnect')
        self.assertFalse(self.v.has(keys[0]))
        self.assertTrue(self.v.has(keys[1]))
        await self.b.scan()
        self.assertFalse(any(self.b.remotes.running(k) for k in keys))
        await self.c.close()
        self.ws.side_effect=[Peer(1,confirm=False)]
        await self.boot()
        await eventually(lambda:self.b.remotes.items[keys[1]].ready)
        self.assertNotIn(keys[0],self.b.remotes.items)

    async def test_no_cached_or_changed_peer(self):
        await self.boot()
        self.ws.return_value=Peer()
        key=await self.remote(0,'pair')
        await eventually(lambda:self.v.has(key))
        await self.c.close()
        self.scan.return_value=([],ROOMS)
        self.ws.reset_mock()
        with patch('bridge.responds',return_value=True):
            await self.boot()
        self.ws.assert_not_called()
        wrong=Peer(1)
        self.ws.return_value=wrong
        self.scan.return_value=(ROOMS,[])
        await self.b.scan()
        await eventually(lambda:wrong.closed)
        self.assertEqual(wrong.actions,[])
        self.assertIn('Сертификат',self.b.remotes.items[key].note)

    async def test_private_authenticated_records(self):
        v=Vault(self.root)
        await v.item('save','sber-id',b'synthetic-secret')
        raw=v.path('sber-id').read_bytes()
        self.assertNotIn(b'synthetic-secret',raw)
        self.assertEqual(self.root.stat().st_mode & 0o777,0o700)
        for path in self.root.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
        v.path('0'*16).write_bytes(raw)
        with self.assertRaises(OSError):
            await v.item('load','0'*16)
        with self.assertRaises(ValueError):
            await v.item('load','../other')
        v.master.unlink()
        with self.assertRaises(OSError):
            await v.item('load','sber-id')
        self.assertFalse(v.master.exists())
