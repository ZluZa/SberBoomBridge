import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from salute_skill import Skill, parse, READY, MORE, ask_bridge


class TestSkill(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = {'messageName':'MESSAGE_TO_SKILL','messageId':0,'sessionId':'session',
            'uuid':{'sub':'owner','userChannel':'test','userId':12},
            'payload':{'device':{'devicesId':'one'},'app_info':{'projectId':'test'},
                       'message':{'original_text':'Привет'}}}
        self.ask=AsyncMock(return_value='Здравствуйте!\nКак дела?')
        self.path='/salute/private-test'
        self.skill=Skill(self.path,parse(self.data)[0],self.ask)
        self.client=TestClient(TestServer(self.skill.app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self):
        return await self.client.post(self.path,json=self.data)

    async def respond(self):
        response=await self.post()
        self.assertEqual(response.status,200)
        result=await response.json()
        self.assertEqual(result['messageName'],'ANSWER_TO_USER')
        for field in ('uuid','messageId','sessionId'):
            self.assertEqual(result[field],self.data[field])
        return result['payload']

    async def test_access(self):
        for path in ['/state','/ask','/chatgpt','/do/speak','/salute/wrong']:
            self.assertEqual((await self.client.post(path,json=self.data)).status,404)
        self.assertEqual((await self.client.post(self.path,json={})).status,400)
        self.data['uuid']['sub']='other'
        self.assertEqual((await self.post()).status,403)
        self.ask.assert_not_awaited()

    async def test_probe(self):
        self.skill.owner=''
        with tempfile.TemporaryDirectory() as d:
            self.skill.candidate=Path(d)/'candidate'
            self.assertEqual((await self.respond())['pronounceText'],READY)
            self.assertEqual(self.skill.candidate.read_text(),parse(self.data)[0])
            self.assertEqual(self.skill.candidate.stat().st_mode & 0o777,0o600)
        self.ask.assert_not_awaited()

    async def test_proxy_protocol(self):
        self.skill.owner=''
        for protocol, expected in [('http',403), ('https, http',403), ('https',200)]:
            response=await self.client.post(self.path,json=self.data,
                headers={'X-Forwarded-Proto':protocol})
            self.assertEqual(response.status,expected)
        self.ask.assert_not_awaited()

    async def test_start_answer_retry_stop(self):
        self.data['payload']['new_session']=True
        self.assertTrue((await self.respond())['auto_listening'])
        self.ask.assert_not_awaited()
        self.data['payload']['new_session']=False
        self.data['messageId']=1
        for _ in range(2):
            result=await self.respond()
            self.assertEqual(result['pronounceText'],'Здравствуйте! Как дела?')
            self.assertTrue(result['finished'])
        self.data['messageId']=2
        self.data['payload']['message']['original_text']='хватит'
        self.assertTrue((await self.respond())['finished'])
        self.data['messageName']='CLOSE_APP'
        self.assertEqual((await self.post()).status,204)
        self.ask.assert_awaited_once_with('Привет')

    async def test_slow(self):
        event=asyncio.Event()
        async def late(text):
            await event.wait()
            return 'Готовый ответ'
        self.ask.side_effect=late
        self.skill.wait=.02
        self.assertEqual((await self.respond())['pronounceText'],MORE)
        self.data['messageId']=1
        self.data['payload']['message']['original_text']='Ответ'
        self.data['payload']['device']['devicesId']='two'
        self.assertIn('нет',(await self.respond())['pronounceText'])
        self.data['payload']['device']['devicesId']='one'
        event.set()
        self.assertEqual((await self.respond())['pronounceText'],'Готовый ответ')
        self.ask.assert_awaited_once()

    async def test_bridge(self):
        app=web.Application()
        async def status(request):
            self.assertEqual(await request.json(),{'action':'status'})
            return web.json_response({'generation':'g','active':'yes','models':{'test':'Test'}})
        async def ask(request):
            self.assertEqual(request.headers['X-Bridge'],'local')
            self.assertEqual(await request.json(),dict(provider='chatgpt',model='test',question='Привет',generation='g'))
            return web.json_response({'answer':'Привет от модели'})
        app.router.add_post('/chatgpt',status)
        app.router.add_post('/ask',ask)
        async with TestServer(app) as server:
            origin=str(server.make_url('/')).rstrip('/')
            options=dict(base_url=origin,headers={'Origin':origin,'X-Bridge':'local'})
            self.skill.ask=lambda text:ask_bridge(text,options=options)
            self.assertEqual((await self.respond())['pronounceText'],'Привет от модели')
