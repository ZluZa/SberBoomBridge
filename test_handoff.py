"""One-time migration simulation. No Keychain, network outside loopback, or live sessions."""
import asyncio
import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
from aiohttp import Fingerprint, web
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from android.handoff import accept, receiver
from android.lan import configure, tls_context
from android.vault import Vault
import sberbox  # Initialise the installed Bridge modules.
from lan_remote import Pairing


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.v = Vault(self.base/'test')
        self.key = 'a'*16
        self.rooms = {self.key}
        self.pairing = Pairing('e434d2ed-c105-4757-939b-e29b3a807e17','fictional-test-key','b'*64)
        self.data = {'pairings':{self.key:vars(self.pairing)},'login':'synthetic-session'}

    async def test_no_replacement_or_other_room(self):
        for rooms,allow in ((set(),True),(self.rooms,False)):
            with self.assertRaises(ValueError):
                await accept(self.v,rooms,self.data,allow)
        self.assertFalse(self.v.has(self.key))
        self.assertFalse(self.v.has('sber-id'))
        await self.v.item('save','sber-id',b'existing')
        with self.assertRaises(FileExistsError):
            await accept(self.v,self.rooms,self.data,True)
        self.assertEqual(await self.v.item('load','sber-id'),b'existing')
        self.assertFalse(self.v.has(self.key))
        await accept(self.v,self.rooms,dict(self.data,login=None),False)
        self.assertEqual(await self.v.pairing('load',self.key),self.pairing)
        with self.assertRaises(FileExistsError):
            await accept(self.v,self.rooms,dict(self.data,login=None),False)

    async def test_one_authenticated_post(self):
        done = asyncio.Event()
        app = receiver(self.v,hashlib.sha256(b'demo').hexdigest(),self.rooms,True,done)
        configure('10.0.0.10/24',self.base)
        path=self.base/'tls-10.0.0.10'
        cert=x509.load_pem_x509_certificate((path/'cert.pem').read_bytes())
        pin=Fingerprint(cert.fingerprint(hashes.SHA256()))
        auth={'Authorization':'Basic '+base64.b64encode(b'bridge:demo').decode()}
        server=TestServer(app)
        async with TestClient(server) as client:
            self.assertEqual((await client.post('/bridge',headers=auth,json=self.data)).status,403)
            site=web.TCPSite(server.runner,'127.0.0.1',0,ssl_context=tls_context(path))
            await site.start()
            url='https://127.0.0.1:'+str(site._server.sockets[0].getsockname()[1])+'/bridge'
            req=client.session
            self.assertEqual((await req.post(url,ssl=pin,json=self.data)).status,401)
            self.assertFalse(done.is_set())
            opts=dict(headers=auth,ssl=pin)
            info=await (await req.get(url,**opts)).json()
            self.assertEqual(info,{'rooms':[self.key],'login':True})
            resp=await req.post(url,json=self.data,**opts)
            self.assertEqual(await resp.json(),{'rooms':1,'login':True})
            self.assertTrue(done.is_set())
            self.assertEqual((await req.post(url,json=self.data,**opts)).status,410)
            self.assertEqual(await self.v.item('load','sber-id'),b'synthetic-session')
            self.assertEqual(await self.v.pairing('load',self.key),self.pairing)
