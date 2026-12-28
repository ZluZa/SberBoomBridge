"""Loopback and optional home HTTPS Debian/Termux entry point. No privileged Android operations."""
import asyncio
import base64
import binascii
import errno
import hashlib
import hmac
import logging
import os
import re
import sys

from android.vault import Vault
from android.lan import allowed, home_interface, tls_context

from aiohttp import web
from bridge import Bridge, LOCAL, application

PORT = 15183
HOST = f'127.0.0.1:{PORT}'
PASSWORD_HASH = LOCAL / 'panel.sha256'
# SberCast speech and probe use WSS only. File and music also need UDP 10001.
ACTIONS = frozenset({'scan', 'discover', 'stop', 'logout', 'begin', 'login', 'address', 'probe',
                     'mix', 'mqtt', 'unmqtt', 'speak', 'boxAir', 'boxAuto', 'boxSpotify', 'boxFile', 'boxTest'})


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


LOGIN_ACTIONS = frozenset({'remember','forgetLogin','restoreLogin'})


def make_app(digest, restart_event=None, *, lan=None, bridge=None):
    bridge = bridge or Bridge(retry_missing=True, login_host=HOST)
    permitted = ACTIONS | LOGIN_ACTIONS if bridge.vault else ACTIONS
    https_host = f"{lan.ip}:{PORT}" if lan else None
    if not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Missing panel password digest')

    @web.middleware
    async def guard(request, handler):
        if request.secure:
            if not lan or request.host != https_host or not allowed(lan, request.remote):
                raise web.HTTPForbidden()
        elif request.host != HOST:
            raise web.HTTPForbidden()
        if not authorize(request.headers.get('Authorization', ''), digest):
            raise web.HTTPUnauthorized(headers={
                'WWW-Authenticate': 'Basic realm="SberBox Bridge"', 'Cache-Control': 'no-store'})
        if request.method == 'POST':
            action = request.match_info.get('name')
            if action is not None and action not in permitted:
                raise web.HTTPBadRequest(text='Эта функция недоступна на SberBox.')
            if not bridge.vault and request.headers.get('X-Remember') == 'yes':
                raise web.HTTPBadRequest(text='Сеанс хранится только в памяти.')
        return await handler(request)

    # Account and remote storage is independent of desktop media receivers.
    app = application(bridge, restart_event, sberbox=True, host=HOST, https_host=https_host)
    app.middlewares.insert(0, guard)
    return app


async def serve():
    restart = asyncio.Event()
    config = LOCAL / 'lan.conf'
    lan = home_interface(config.read_text().strip()) if config.exists() else None
    bridge = Bridge(retry_missing=True, login_host=HOST, vault=Vault(LOCAL / 'vault'))
    app = make_app(PASSWORD_HASH.read_text().strip(), restart, lan=lan, bridge=bridge)
    runner = web.AppRunner(app, handle_signals=True, access_log=None, shutdown_timeout=4)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', PORT).start()
        bridge.restore_enabled = True
        bridge.resume_saved()
        print(f'SberBox Bridge ready on http://{HOST}/', flush=True)
        if lan:
            ctx = tls_context(LOCAL / ('tls-' + str(lan.ip)))
            # The boot broadcast can precede Wi-Fi. Never fall back to a wildcard bind.
            while not restart.is_set():
                site = web.TCPSite(runner, str(lan.ip), PORT, ssl_context=ctx)
                try:
                    await site.start()
                    print(f'Home panel ready on https://{lan.ip}:{PORT}/', flush=True)
                    break
                except OSError as exc:
                    await site.stop()
                    if exc.errno != errno.EADDRNOTAVAIL:
                        raise
                    try:
                        await asyncio.wait_for(restart.wait(), 10)
                    except asyncio.TimeoutError:
                        pass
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
