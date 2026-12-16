"""Ephemeral Sber ID window for macOS. Communication is by private pipes."""
import asyncio
import base64
import contextlib
import json
import ssl
from pathlib import Path

from receiver import LOCAL
from aiosber.auth.pkce import PkceParams, build_authorize_url
from aiosber.const import DEFAULT_PARTNER_NAME, ROOT_CA_PEM

HELPER = LOCAL / 'SberLogin'


def launch_data(params):
    return json.dumps(dict(
        url=build_authorize_url(params, partner_name=DEFAULT_PARTNER_NAME),
        anchor=base64.b64encode(ssl.PEM_cert_to_DER_cert(ROOT_CA_PEM)).decode('ascii'),
    )).encode()


class WindowError(Exception):
    pass


async def authorize(params, *, check=False):
    if not HELPER.is_file():
        raise WindowError('Окно входа не установлено. Запустите bash build-login.sh.')
    args = ['--check'] if check else []
    proc = await asyncio.create_subprocess_exec(
        str(HELPER), *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    try:
        async with asyncio.timeout(320):
            output, _ = await proc.communicate(launch_data(params))
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
    if check:
        print(output.decode(errors='replace'))
    if proc.returncode:
        raise WindowError({
            10: 'Параметры входа или сертификат не прошли проверку.',
            11: 'Время входа истекло. Откройте Сбер ID снова.',
            12: 'Окно входа закрыто.',
            13: 'Сбер ID не загрузился. Проверьте соединение и повторите.',
        }.get(proc.returncode, 'Не удалось открыть окно Сбер ID.'))
    return output.decode()


if __name__ == '__main__':
    asyncio.run(authorize(PkceParams.generate(), check=True))
