"""One-time Bridge migration. Both peers use loopback over an explicit ADB forward."""
import argparse
import asyncio
import base64
import hashlib
import logging
from pathlib import Path
import re
import sys

from aiohttp import ClientSession, ClientTimeout, Fingerprint, web

from android.lan import ROOT, home_interface, tls_context

URL = 'https://127.0.0.1:15184/bridge'
MAC = 'http://127.0.0.1:5182/state'


async def accept(vault, rooms, data, include_login):
    """Only import locally known rooms, never replace existing records."""
    from lan_remote import Pairing
    if not isinstance(data, dict) or set(data) != {'pairings','login'}:
        raise ValueError()
    records, login = data['pairings'], data['login']
    if not isinstance(records, dict) or not set(records) <= rooms:
        raise ValueError()
    if login is not None and (not include_login or not isinstance(login,str)
                              or not 1 <= len(login.encode()) <= 16384):
        raise ValueError()
    if not records and login is None:
        raise ValueError()
    parsed = {room: Pairing(**p) for room,p in records.items()}
    if any(vault.has(room) for room in parsed) or (login and vault.has('sber-id')):
        raise FileExistsError()
    for room, pairing in parsed.items():
        await vault.pairing('save',room,pairing)
    if login:
        await vault.item('save','sber-id',login.encode())
    return {'rooms':len(parsed),'login':bool(login)}


def receiver(vault, digest, rooms, include_login, done):
    from sberbox import authorize
    async def transfer(request):
        if request.remote != '127.0.0.1' or not request.secure:
            raise web.HTTPForbidden()
        if not authorize(request.headers.get('Authorization',''),digest):
            raise web.HTTPUnauthorized()
        if done.is_set():
            raise web.HTTPGone()
        if request.method == 'GET':
            return web.json_response({'rooms':sorted(k for k in rooms if not vault.has(k)),
                                      'login':include_login and not vault.has('sber-id')})
        if request.content_type != 'application/json':
            raise web.HTTPBadRequest()
        try:
            body = await request.json()
            if done.is_set():
                raise web.HTTPGone()
            result = await accept(vault,rooms,body,include_login)
        except FileExistsError:
            raise web.HTTPConflict() from None
        except (ValueError,TypeError,AttributeError,OverflowError,RecursionError):
            raise web.HTTPBadRequest() from None
        done.set()
        return web.json_response(result)

    app = web.Application(client_max_size=128*1024)
    app.router.add_get('/bridge',transfer,allow_head=False)
    app.router.add_post('/bridge',transfer)
    return app


async def receive(include_login):
    from sberbox import PASSWORD_HASH, Vault
    from speakers import recent, CACHE
    iface = home_interface((ROOT/'lan.conf').read_text().strip())
    context = tls_context(ROOT/('tls-'+str(iface.ip)))
    rooms = {hashlib.sha256(i.encode()).hexdigest()[:16] for i in recent(CACHE)}
    done = asyncio.Event()
    app = receiver(Vault(ROOT/'vault'), PASSWORD_HASH.read_text().strip(), rooms, include_login, done)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        await web.TCPSite(runner,'127.0.0.1',15184,ssl_context=context).start()
        print('Bridge import ready for 180 seconds',flush=True)
        await asyncio.wait_for(done.wait(),180)
        print('Import finished',flush=True)
    finally:
        await runner.cleanup()


async def send(include_login):
    # Run from the user's macOS Bridge installation. Reuse its application APIs.
    if sys.platform != 'darwin':
        raise ValueError()
    from saved_login import SavedLogin
    from mac_keychain import HELPER
    if HELPER.resolve() != (Path.cwd()/'.local/RemoteKeys').resolve():
        raise ValueError()
    from receiver import LOCAL
    from lan_remote import keychain
    if LOCAL.resolve() != HELPER.parent.resolve():
        raise ValueError()
    line = (ROOT/'bridge-https-sha256.txt').read_text().splitlines()[0]
    pin = bytes.fromhex(line.split('=',1)[1].replace(':',''))
    if len(pin) != 32:
        raise ValueError()
    password = (ROOT/'bridge-password.txt').read_bytes().strip()
    target = dict(ssl=Fingerprint(pin), allow_redirects=False,
                  headers={'Authorization':'Basic '+base64.b64encode(b'bridge:'+password).decode()})
    async with ClientSession(timeout=ClientTimeout(total=12), trust_env=False) as http:
        async with http.get(URL,**target) as response:
            if response.status != 200:
                raise ValueError()
            available = await response.json()
        async with http.get(MAC,allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError()
            state = await response.json()
        if state.get('busy') or state.get('active') or state.get('sberbox'):
            raise ValueError()
        if include_login and not (available['login'] and state.get('loginSaved')
                                  and state.get('signed') and not state.get('loginWarning')):
            raise ValueError()
        records = {}
        for room,device in state['devices'].items():
            if (room in available['rooms'] and re.fullmatch('[a-f0-9]{16}',room)
                    and device['remote'].get('saved')):
                records[room] = vars(await keychain('load',room))
        login = SavedLogin()
        if include_login and not await login.load():
            raise ValueError()
        async with http.post(URL,json={'pairings':records,'login':login.token},**target) as response:
            if response.status != 200:
                raise ValueError()
            result = await response.json()
            if result != {'rooms':len(records),'login':include_login}:
                raise ValueError()
            print('Imported rooms:',len(records),'Sber ID:',include_login)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=('receive','send'))
    parser.add_argument('--include-login',action='store_true')
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run((receive if args.mode=='receive' else send)(args.include_login))
    except Exception as error:
        print('Bridge migration stopped:',type(error).__name__,file=sys.stderr)
        sys.exit(1)
