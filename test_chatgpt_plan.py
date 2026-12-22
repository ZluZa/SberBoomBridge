"""Loopback and mock transport only. RSA keys and credentials are synthetic."""
import base64
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric import rsa

from bridge import Bridge, application, HOST, URL
from chatgpt_plan import ChatGPTPlan, API, DIRECT, ISSUER, AnswerError, read_answer
from speakers import Speaker


class PlanTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = dict(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key(), as_dict=True),
                       kid='local', alg='RS256')

    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.home)/'clients.json'
        self.plan = ChatGPTPlan(self.path, HOST, httpx.MockTransport(self.handle))
        self.issued = 'oaiapp_bridge-test'
        self.scope = DIRECT
        self.claims = {}
        self.refreshed = False
        self.revoked = False
        self.calls = 0

    def handle(self, request):
        path = request.url.path
        if path.endswith('/oauth/token'):
            form = parse_qs(request.content.decode())
            self.assertEqual(form['client_id'], [self.issued])
            self.assertEqual(form['resource'], [API])
            if form['grant_type'] == ['refresh_token']:
                self.assertEqual(form['refresh_token'], ['fake-refresh'])
                self.refreshed = True
                return httpx.Response(200, json=dict(access_token='new-access',refresh_token='rotated',expires_in=500))
            self.assertEqual(form['redirect_uri'],self.params['redirect_uri'])
            digest = hashlib.sha256(form['code_verifier'][0].encode()).digest()
            self.assertEqual(self.params['code_challenge'][0],base64.urlsafe_b64encode(digest).decode().rstrip('='))
            payload = dict(iss=ISSUER, aud=self.issued, sub='fake-identity', exp=int(time.time())+600,
                           nonce=self.params['nonce'][0])
            payload.update(self.claims)
            token = jwt.encode(payload, self.key, algorithm='RS256', headers={'kid':'local'})
            return httpx.Response(200, json=dict(id_token=token,scope=self.scope,expires_in=7200,
                                                access_token='fake-access',refresh_token='fake-refresh'))
        if path.endswith('/oauth/revoke'):
            self.revoked = True
            self.assertEqual(parse_qs(request.content.decode())['token'],['rotated' if self.refreshed else 'fake-refresh'])
            return httpx.Response(200)
        if path.endswith('/jwks.json'):
            return httpx.Response(200,json={'keys':[self.jwk]})
        expected = 'new-access' if self.refreshed else 'fake-access'
        self.assertEqual(request.headers.get('Authorization'), 'Bearer '+expected)
        if path == '/v1/models':
            return httpx.Response(200,json={'models':[dict(slug='fake',display_name='Test',visibility='list'),
                                                      dict(slug='private',visibility='hidden')]})
        self.assertEqual(path, '/v1/responses')
        data = json.loads(request.content)
        self.assertEqual(data['input'],[dict(role='user',content='Проверка')])
        self.assertTrue(data['stream'])
        self.assertFalse(data['store'])
        self.calls += 1
        return httpx.Response(200,text='data: {"type":"response.output_text.delta","delta":"Тест"}\n\n'
                                       'data: {"type":"response.completed"}\n\n')

    def prepare(self, url=None):
        self.params = parse_qs(urlsplit(url or self.plan.begin('')).query)
        return dict(state=self.params['state'][0],client_id=self.issued,code='fake-code')

    async def test_login_refresh_and_reuse(self):
        callback = self.prepare()
        self.assertEqual(self.params['client_id'],['dynamic_agent_client'])
        self.assertIn(DIRECT,self.params['scope'][0])
        await self.plan.finish(callback)
        data = self.plan.info()
        self.assertEqual(data['models'],{'fake':'Test'})
        for value in ('fake-access','fake-refresh','fake-identity','fake-code'):
            self.assertNotIn(value,self.path.read_text()+str(data))
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
        self.plan.session.expires = 0
        self.assertEqual(await self.plan.ask('Проверка','fake',data['generation']),'Тест')
        self.assertTrue(self.refreshed)
        await self.plan.logout()
        self.assertTrue(self.revoked)
        self.assertFalse(self.plan.info()['active'])
        second = ChatGPTPlan(self.path,HOST)
        auth = parse_qs(urlsplit(second.begin(self.issued)).query)
        self.assertEqual(auth['ext_agent_host_id'],self.params['ext_agent_host_id'])
        self.assertNotIn('agent_name_hint',auth)

    async def test_callback_and_identity(self):
        callback = self.prepare()
        with self.assertRaises(AnswerError):
            await self.plan.finish(dict(callback,state='bad'))
        await self.plan.finish(callback)
        with self.assertRaises(AnswerError):
            await self.plan.finish(callback)
        original = self.plan.session
        for claim, value in [('nonce','bad'),('aud','bad'),('iss','bad'),('exp',0),('sub','different')]:
            self.claims = {claim:value}
            with self.assertRaises((ValueError, jwt.PyJWTError, AnswerError)):
                await self.plan.finish(self.prepare())
            self.assertIs(self.plan.session,original)
        self.assertEqual(self.calls,0)

    async def test_declined_and_missing_scope(self):
        with self.assertRaises(AnswerError):
            await self.plan.finish(dict(self.prepare(),error='access_denied'))
        self.scope='openid'
        with self.assertRaisesRegex(AnswerError,'подписку'):
            await self.plan.finish(self.prepare())
        self.assertIsNone(self.plan.session)
        self.assertFalse(self.plan.pending)

    async def test_partial_text_not_spoken(self):
        for ending in ('', 'data: [DONE]', 'data: {"type":"response.incomplete"}',
                'data: {"type":"response.failed","response":{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}}'):
            with self.assertRaises(AnswerError):
                await read_answer(httpx.Response(200,text='data: {"type":"response.output_text.delta","delta":"X"}\n\n'+ending))

    async def test_panel_roundtrip(self):
        b = Bridge()
        b.chatgpt = self.plan
        speaker = Speaker('Test','0','sberboom_one','10.254.253.7')
        key = b.key(speaker)
        b.account[key] = speaker
        b.backend = AsyncMock()
        b.session = AsyncMock(return_value=AsyncMock())
        h = {'Host':HOST,'Origin':URL,'X-Bridge':'local','X-Speaker':key}
        with patch('bridge.with_cache',return_value=([speaker],[])):
            async with TestClient(TestServer(application(b))) as c:
                async def post(path, **data):
                    return await c.post('/'+path,headers=h,json=data)
                self.assertEqual((await c.post('/chatgpt',headers={'Host':HOST})).status,403)
                login = await (await post('chatgpt',action='begin')).json()
                result = await c.get('/auth/callback',params=self.prepare(login['url']),headers={'Host':HOST})
                self.assertIn('подключён',await result.text())
                state = await (await post('chatgpt',action='status')).json()
                ask = dict(question='Проверка',provider='chatgpt',model='fake',generation=state['generation'])
                self.assertEqual((await post('ask',**dict(ask,generation='stale'))).status,400)
                answer = await (await post('ask',**ask)).json()
                speech = dict(text=answer['answer'],generation=state['generation'],speechSession=b.speech_session)
                self.assertEqual((await post('do/speak',**speech)).status,428)
                h['X-Direct-Audio']='once'
                self.assertEqual((await post('do/speak',**dict(speech,speechSession='old'))).status,412)
                self.assertEqual((await post('do/speak',**speech)).status,200)
                await b.task
                b.session.assert_awaited_once_with(speaker)
                b.session.return_value.async_speak.assert_awaited_once_with('Тест')
                self.assertEqual(self.calls,1)
                await post('chatgpt',action='logout')
                self.assertEqual((await post('do/speak',**speech)).status,412)

    async def test_sberbox_authenticated_callback(self):
        from sberbox import HOST as box_host, make_app
        b=Bridge(login_host=box_host)
        b.chatgpt.transport=self.plan.transport
        b.chatgpt.path=self.path
        self.plan=b.chatgpt
        h={'Host':box_host, 'Origin':'http://'+box_host, 'X-Bridge':'local',
           'Authorization':'Basic '+base64.b64encode(b'bridge:demo').decode()}
        app=make_app(hashlib.sha256(b'demo').hexdigest(),bridge=b)
        with patch('bridge.with_cache',return_value=([],[])):
            async with TestClient(TestServer(app)) as c:
                self.assertEqual((await c.post('/chatgpt',headers={'Host':box_host})).status,401)
                self.assertEqual((await c.get('/auth/callback',headers={'Host':box_host})).status,401)
                result=await c.post('/chatgpt',headers=h,json={'action':'begin'})
                callback=self.prepare((await result.json())['url'])
                self.assertEqual(self.params['redirect_uri'],['http://127.0.0.1:15183/auth/callback'])
                r=await c.get('/auth/callback',headers=h,params=callback)
                self.assertIn('подключён',await r.text())
                state=await (await c.get('/state',headers=h)).json()
                self.assertTrue(state['sberbox'] and state['speechSession'])
                info=await (await c.post('/chatgpt',headers=h,json={'action':'status'})).json()
                self.assertEqual(info['models'],{'fake':'Test'})
                answer=await c.post('/ask',headers=h,json=dict(provider='chatgpt',question='Проверка',
                                    model='fake',generation=info['generation']))
                self.assertEqual((await answer.json())['answer'],'Тест')
                self.assertNotIn('fake-access',str(info)+str(state))
