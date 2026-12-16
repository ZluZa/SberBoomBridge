"""Loopback-only Debian/Termux entry point. No privileged Android operations."""
import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import os
import re
import sys

from aiohttp import web
from bridge import Bridge, LOCAL, application

PORT = 15183
HOST = f'127.0.0.1:{PORT}'
PASSWORD_HASH = LOCAL / 'panel.sha256'
# SberCast speech and probe use WSS only. File and music also need UDP 10001.
ACTIONS = frozenset({'scan', 'discover', 'stop', 'logout', 'begin', 'login', 'address', 'probe',
                     'mix', 'mqtt', 'unmqtt', 'speak'})


def authorize(header, digest):
    try:
        scheme, encoded = header.split(' ', 1)
        if scheme.lower() != 'basic':
            return False
        user, password = base64.b64decode(encoded, validate=True).split(b':', 1)
    except (ValueError, binascii.Error):
        return False
    return (user == b'bridge' and bool(password)
            and hmac.compare_digest(hashlib.sha256(password).hexdigest(), digest))


def make_app(digest, restart_event=None):
    if not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Missing panel password digest')

    @web.middleware
    async def guard(request, handler):
        if request.host != HOST:
            raise web.HTTPForbidden()
        if not authorize(request.headers.get('Authorization', ''), digest):
            raise web.HTTPUnauthorized(headers={
                'WWW-Authenticate': 'Basic realm="SberBox Bridge"', 'Cache-Control': 'no-store'})
        if request.method == 'POST':
            action = request.match_info.get('name')
            if action is not None and action not in ACTIONS:
                raise web.HTTPBadRequest(text='Эта функция недоступна на SberBox.')
            if request.headers.get('X-Remember') == 'yes':
                raise web.HTTPBadRequest(text='Сеанс хранится только в памяти.')
        return await handler(request)

    # No settings path means no automatic receivers or persisted remote keys.
    app = application(Bridge(retry_missing=True), restart_event, sberbox=True, host=HOST)
    app.middlewares.insert(0, guard)
    return app


async def serve():
    restart = asyncio.Event()
    app = make_app(PASSWORD_HASH.read_text().strip(), restart)
    runner = web.AppRunner(app, handle_signals=True, access_log=None, shutdown_timeout=4)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', PORT).start()
        print(f'SberBox Bridge ready on http://{HOST}/', flush=True)
        await restart.wait()
    finally:
        await runner.cleanup()


if __name__ == '__main__':
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(serve())
    except (web.GracefulExit, KeyboardInterrupt):
        pass
    else:
        os.execv(sys.executable, [sys.executable, *sys.argv])
