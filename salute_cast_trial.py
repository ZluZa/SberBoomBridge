"""Time-limited Code -> SberBox -> ChatGPT -> SberCast trial. No public panel."""
import asyncio
import hmac
import json
import re
import secrets
import time
from pathlib import Path
from aiohttp import web
import httpx

from salute_skill import LOCAL, PORT, private_file, panel_options

SCENARIO = LOCAL / 'voice-trial.sc'
WINDOW = 600


def eligible(state, room):
    targets = [k for k, d in state['devices'].items() if d['name'] == room
               and d.get('account') and d.get('address')]
    if len(targets) != 1 or not state['signed'] or state['busy']:
        raise RuntimeError('Speaker unavailable or ambiguous')
    return targets[0]


class CastTrial:
    max_body = 1024

    def __init__(self, path, room, transport=None):
        self.path = path
        self.room = room
        self.task = None
        if transport is None:
            options = panel_options()
        else:
            origin = 'http://127.0.0.1:15183'
            options = dict(base_url=origin, headers={'Origin':origin,'X-Bridge':'local'})
        self.http = httpx.AsyncClient(**options, trust_env=False, timeout=90, transport=transport)

    async def prepare(self):
        state = (await self.http.get('/state')).raise_for_status().json()
        self.key = eligible(state, self.room)
        self.session = state['speechSession']
        plan = (await self.http.post('/chatgpt', json={'action':'status'})).raise_for_status().json()
        if not plan['active'] or not plan['models']:
            raise RuntimeError('Sign in to ChatGPT in Bridge')
        self.generation = plan['generation']
        self.model = next(iter(plan['models']))

    async def check_room(self):
        state = (await self.http.get('/state')).raise_for_status().json()
        if eligible(state,self.room) != self.key or self.session != state['speechSession']:
            raise RuntimeError('Bridge or room changed')

    async def speak(self, question):
        stage = 'state'
        try:
            await self.check_room()
            stage = 'ChatGPT'
            start = time.monotonic()
            r = await self.http.post('/ask',json=dict(provider='chatgpt',question=question,
                model=self.model,generation=self.generation))
            answer = r.raise_for_status().json()['answer']
            if not isinstance(answer,str) or not 0 < len(answer.strip()) <= 1000:
                raise ValueError()
            print('ChatGPT OK',round(time.monotonic()-start,2),'seconds',len(answer),'chars',flush=True)
            # Let the assistant finish its brief confirmation before switching audio.
            await asyncio.sleep(max(0, 3.5-(time.monotonic()-start)))
            stage = 'SberCast'
            await self.check_room()
            r = await self.http.post('/do/speak', headers={'X-Speaker':self.key,'X-Direct-Audio':'once'},
                json=dict(text=answer,speechSession=self.session,generation=self.generation))
            state = r.raise_for_status().json()
            async with asyncio.timeout(25):
                while state['busy']:
                    await asyncio.sleep(.35)
                    state = (await self.http.get('/state')).raise_for_status().json()
            ok = state['status']=='Колонка приняла текст для озвучки.'
            print('SberCast ACK',ok,flush=True)
            return ok
        except Exception as exc:
            print(stage, type(exc).__name__, getattr(getattr(exc,'response',None),'status_code',None),flush=True)
            return False

    async def handle(self, request):
        if not hmac.compare_digest(request.path.encode(),self.path.encode()):
            raise web.HTTPNotFound()
        proto = request.headers.getall('X-Forwarded-Proto',[])
        forwarded = request.headers.get('Forwarded','').lower()
        # This proxy can omit the header. Authentication must not rely on it.
        if (proto and proto != ['https']) or re.search(r'proto="?http(?:[";, ]|$)',forwarded):
            print('Dropped request: insecure or ambiguous forwarding',flush=True)
            raise web.HTTPForbidden()
        print('Trial route reached',time.strftime('%H:%M:%S'),'protocol header',bool(proto),flush=True)
        try:
            data = await request.json()
        except (ValueError,TypeError,RecursionError):
            raise web.HTTPBadRequest() from None
        if not isinstance(data,dict) or not isinstance(data.get('question'),str):
            print('Wrong JSON fields',flush=True)
            raise web.HTTPBadRequest()
        self.accept(data)
        return web.json_response({'accepted':True}, status=202,headers={'Cache-Control':'no-store'})

    def accept(self, data):
        if set(data) != {'question'}:
            raise web.HTTPBadRequest()
        question=' '.join(data['question'].split())
        if not re.fullmatch(r'почему н[её]бо голубое[?!.]?',question.lower()):
            raise web.HTTPBadRequest()
        if self.task is None:
            print('Trial question accepted',time.strftime('%H:%M:%S'),flush=True)
            self.task = asyncio.create_task(self.speak(question))

    def finished(self):
        return self.task is not None

    async def close(self, app):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
        if self.http is not None:
            await self.http.aclose()

    def app(self):
        app=web.Application(client_max_size=self.max_body)
        app.router.add_post('/salute/{key}',self.handle)
        app.on_cleanup.append(self.close)
        return app


class VoiceQuestions(CastTrial):
    """Three separate single-use capabilities for one short private draft test."""
    def __init__(self, path, room, transport=None):
        super().__init__(path, room, transport)
        self.init_window()

    def init_window(self):
        self.window = secrets.token_hex(12)
        self.tickets = [secrets.token_urlsafe(32) for _ in range(3)]
        self.used = set()
        self.expires = time.monotonic() + WINDOW
        self.until_ms = int((time.time() + WINDOW) * 1000)

    def scenario(self, host):
        if not re.fullmatch(r'https://[a-zA-Z0-9.-]+[.]lhr[.]life', host):
            raise ValueError('Unexpected trial domain')
        template = Path(__file__).with_name('salute_code') / 'questions.sc.template'
        return (template.read_text().replace('TRIAL_ENDPOINT', host+self.path)
                .replace('WINDOW_ID', self.window).replace('WINDOW_END', str(self.until_ms))
                .replace('TICKETS', json.dumps(self.tickets)))

    def accept(self, data):
        if time.monotonic() >= self.expires:
            raise web.HTTPGone()
        if set(data) != {'question','ticket'} or not isinstance(data['ticket'],str):
            raise web.HTTPBadRequest()
        ticket = data['ticket']
        if not ticket.isascii() or not any(hmac.compare_digest(ticket, item) for item in self.tickets):
            raise web.HTTPForbidden()
        if ticket in self.used:
            raise web.HTTPGone()
        self.used.add(ticket)
        question = ' '.join(data['question'].split())
        if (not 0 < len(question) <= 2000 or not question.isprintable()
                or question.casefold().rstrip('!?.') in ('хватит','стоп','выход','отмена','закончи','закрыть','/stop','/start')):
            raise web.HTTPBadRequest()
        if self.task and not self.task.done():
            raise web.HTTPConflict()
        print('Voice question accepted',len(self.used),time.strftime('%H:%M:%S'),flush=True)
        self.task = asyncio.create_task(self.speak(question))

    def finished(self):
        return len(self.used) == len(self.tickets)

    max_body = 16384


async def serve_trial(room, free_form=False):
    """Bound the lifetime of the test receiver and its SSH forward."""

    trial = (VoiceQuestions if free_form else CastTrial)('/salute/'+secrets.token_urlsafe(32), room)
    return await run_trial(trial, free_form)


async def run_trial(trial, free_form, publish=None):
    hostfile = LOCAL / 'localhost-run.host'
    path, room = trial.path, trial.room
    runner = web.AppRunner(trial.app(), access_log=None)
    await runner.setup()
    tunnel = watcher = None
    bound = False

    async def report_domains(stream):
        while line := await stream.readline():
            match = re.search(rb'https://[a-zA-Z0-9.-]+[.]lhr[.]life\b', line)
            if match:
                if publish:
                    publish(trial.scenario(match[0].decode()))
                    continue
                if free_form:
                    private_file(SCENARIO,trial.scenario(match[0].decode()))
                print('HTTPS', time.strftime('%H:%M:%S'), match[0].decode(), flush=True)

    try:
        if not hostfile.is_file():
            raise RuntimeError('Verify the SSH host key for localhost.run first')
        await trial.prepare()
        await web.TCPSite(runner, '127.0.0.1', PORT).start()
        bound = True
        if not free_form:
            private_file(LOCAL/'salute-path', path)
        print('Up to three questions for' if free_form else 'One question for',room,time.strftime('%H:%M:%S'),flush=True)
        tunnel = await asyncio.create_subprocess_exec(
            'ssh','-F','/dev/null','-T','-o',f'UserKnownHostsFile={hostfile}',
            '-o','GlobalKnownHostsFile=/dev/null','-o','StrictHostKeyChecking=yes',
            '-o','HostKeyAlgorithms=ssh-ed25519','-o','IdentityAgent=none',
            '-o','IdentitiesOnly=yes','-o','PubkeyAuthentication=no','-o','BatchMode=yes',
            '-o','ServerAliveInterval=30','-o','ExitOnForwardFailure=yes','-o','ConnectTimeout=10',
            '-R',f'80:127.0.0.1:{PORT}','nokey@localhost.run',stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
        watcher = asyncio.create_task(report_domains(tunnel.stdout))
        async with asyncio.timeout(WINDOW):
            while not trial.finished() and not watcher.done():
                await asyncio.sleep(.2)
            if trial.task:
                return await trial.task
            print('SSH tunnel disconnected')
            return False
    except TimeoutError:
        print('Test window expired')
        return False
    finally:
        if tunnel and tunnel.returncode is None:
            try:
                tunnel.terminate()
                await asyncio.wait_for(tunnel.wait(), 3)
            except TimeoutError:
                tunnel.kill()
                await tunnel.wait()
            except ProcessLookupError:
                pass
        if watcher:
            await asyncio.gather(watcher, return_exceptions=True)
        await runner.cleanup()
        if publish:
            publish('')
        elif bound and free_form:
            SCENARIO.unlink(missing_ok=True)
        elif bound:
            private_file(LOCAL/'salute-path', '/salute/'+secrets.token_urlsafe(32))
        print('Trial closed, secret rotated',flush=True)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--room', required=True, help='Exact SberBoom name from Bridge')
    parser.add_argument('--free-form',action='store_true',help='Allow three non-sensitive spoken questions through localhost.run')
    args=parser.parse_args()
    try:
        raise SystemExit(0 if asyncio.run(serve_trial(args.room,args.free_form)) else 1)
    except KeyboardInterrupt:
        pass
