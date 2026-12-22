import asyncio
import json
import unittest
from unittest.mock import patch
import httpx
from aiohttp.test_utils import TestClient,TestServer
from salute_cast_trial import CastTrial,eligible


class TestCastTrial(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state={'signed':True,'busy':False,'speechSession':'s',
            'devices':{'room1':{'name':'one','account':True,'address':'local'},
                       'room2':{'name':'two','account':True,'address':'local'}}}
        self.calls=[]
        self.question={'question':'Почему небо голубое?'}
        self.path='/salute/private-test'
        self.trial=CastTrial(self.path,'two',httpx.MockTransport(self.local))
        await self.trial.prepare()
        self.client=TestClient(TestServer(self.trial.app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def local(self,req):
        path=req.url.path
        if path=='/state':
            return httpx.Response(200,json=self.state)
        if path=='/chatgpt':
            return httpx.Response(200,json={'active':True,'generation':'g','models':{'model':'name'}})
        self.calls.append((path,json.loads(req.content),req.headers))
        if path=='/ask':
            return httpx.Response(200,json={'answer':'Ответ от модели'})
        if path=='/do/speak':
            return httpx.Response(200,json={'busy':False,'status':'Колонка приняла текст для озвучки.'})
        raise AssertionError(path)

    async def post(self,data,path=None):
        return await self.client.post(path or self.path,json=data,headers={'X-Forwarded-Proto':'https'})

    async def test_only_one_question_and_correct_room(self):
        with patch('salute_cast_trial.asyncio.sleep',new_callable=unittest.mock.AsyncMock):
            for _ in range(2):
                response=await self.post(self.question)
                self.assertEqual(response.status,202)
                self.assertEqual(await response.json(),{'accepted':True})
            self.assertTrue(await self.trial.task)
        self.assertEqual([c[0] for c in self.calls],['/ask','/do/speak'])
        self.assertEqual(self.calls[0][1]['question'],self.question['question'])
        self.assertEqual(self.calls[1][1],{'text':'Ответ от модели','speechSession':'s','generation':'g'})
        self.assertEqual(self.calls[1][2]['X-Speaker'],'room2')
        self.assertEqual(self.calls[1][2]['X-Direct-Audio'],'once')

    async def test_reject(self):
        for path in ['/ask','/do/speak','/salute/wrong','/state','/chatgpt']:
            self.assertEqual((await self.post(self.question,path)).status,404)
        for data in [{'question':'Привет'},dict(self.question,speaker='room1'),{},['test']]:
            self.assertEqual((await self.post(data)).status,400)
        for headers in [{'X-Forwarded-Proto':'http'},{'Forwarded':'proto=http'}]:
            self.assertEqual((await self.client.post(self.path,json=self.question,headers=headers)).status,403)
        self.assertIsNone(self.trial.task)

    async def test_no_forwarding_header(self):
        denied=await self.client.post(self.path,json={'question':'другая фраза'})
        self.assertEqual(denied.status,400)
        self.assertIsNone(self.trial.task)
        with patch('salute_cast_trial.asyncio.sleep',new_callable=unittest.mock.AsyncMock):
            self.assertEqual((await self.client.post(self.path,json=self.question)).status,202)
            self.assertTrue(await self.trial.task)

    async def test_changed_session(self):
        self.state['speechSession']='other'
        await self.post(self.question)
        self.assertFalse(await self.trial.task)
        self.assertEqual(self.calls,[])

    async def test_ambiguous(self):
        self.state['devices']['room1']['name']='two'
        with self.assertRaises(RuntimeError):
            eligible(self.state,'two')


class VoiceQuestionsTest(unittest.IsolatedAsyncioTestCase):
    local = TestCastTrial.local

    async def asyncSetUp(self):
        from salute_cast_trial import VoiceQuestions
        self.state = {'signed':True, 'busy':False, 'speechSession':'s',
                      'devices':{'main':{'name':'one','account':True,'address':'local'}}}
        self.calls = []
        self.trial = VoiceQuestions('/salute/private', 'one', httpx.MockTransport(self.local))
        await self.trial.prepare()
        self.client = TestClient(TestServer(self.trial.app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def send(self, index, phrase, **extra):
        return (await self.client.post(self.trial.path,json=dict(ticket=self.trial.tickets[index],
            question=phrase, **extra))).status

    async def test_free_questions(self):
        questions = ['Как работает компас?', 'Сочини хокку о коте', 'Сколько будет 12 плюс 7?']
        with patch('salute_cast_trial.asyncio.sleep',new_callable=unittest.mock.AsyncMock):
            for i, phrase in enumerate(questions):
                self.assertEqual(await self.send(i, phrase), 202)
                self.assertTrue(await self.trial.task)
                self.assertEqual(await self.send(i, 'Повтори'), 410)
        self.assertTrue(self.trial.finished())
        self.assertEqual([body['question'] for url,body,_ in self.calls if url=='/ask'], questions)
        self.assertEqual([h['X-Speaker'] for url,_,h in self.calls if url=='/do/speak'], ['main']*3)

    async def test_no_access(self):
        for ticket in ['bad','ы']:
            r = await self.client.post(self.trial.path,json={'ticket':ticket,'question':'тест'})
            self.assertEqual(r.status,403)
        self.assertEqual(await self.send(0,'пример',room='another'),400)
        for i,phrase in enumerate(['Хватит!','  ','я'*2001]):
            self.assertEqual(await self.send(i,phrase),400)
        self.assertIsNone(self.trial.task)

    async def test_busy_expired(self):
        self.trial.task = asyncio.create_task(asyncio.sleep(50))
        self.assertEqual(await self.send(0,'Привет'),409)
        self.trial.expires = 0
        self.assertEqual(await self.send(1,'Привет'),410)
        self.assertFalse(self.calls)

    async def test_template(self):
        src = self.trial.scenario('https://a.app.lhr.life')
        self.assertIn('Слушаю.',src)
        # A physical speaker sends the full invocation, unlike Studio's /start.
        self.assertIn('q!: * домашний мост *', src)
        self.assertIn('event!: noMatch', src)
        self.assertIn('$client.bridgeReadyUntil = 0;', src)
        self.assertIn(str(self.trial.until_ms), src)
        self.assertIn('https://a.app.lhr.life/salute/private',src)
        for ticket in self.trial.tickets:
            self.assertEqual(src.count(ticket),1)
        for forbidden in ('небо', 'WINDOW_', 'TICKETS','TRIAL_ENDPOINT','/ask','/do/speak'):
            self.assertNotIn(forbidden,src)
        with self.assertRaises(ValueError):
            self.trial.scenario('http://a.app.lhr.life')
