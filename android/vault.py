"""Private Termux storage. Never include these files in a checkout or shared storage."""
import json
import os
import re
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM



class Vault:
    """Device-local key, not Android Keystore. Full Termux access exposes both files."""
    def __init__(self, directory):
        self.root = Path(directory)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self.master = self.root / 'device.key'

    def path(self, name):
        if not re.fullmatch(r'sber-id|chatgpt|[0-9a-f]{16}', name):
            raise ValueError('Invalid record')
        return self.root / (name + '.enc')

    def has(self, name):
        return self.path(name).is_file()

    def write(self, path, data):
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as out:
            tmp = Path(out.name)
            try:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)

    def cipher(self):
        if not self.master.exists():
            if any(self.root.glob('*.enc')):
                raise OSError('Missing device key')
            self.write(self.master, AESGCM.generate_key(bit_length=256))
        key = self.master.read_bytes()
        if len(key) != 32:
            raise OSError('Invalid device key')
        return AESGCM(key)

    async def item(self, action, name, data=b''):
        # Short synchronous atomic writes also prevent stale writes after logout.
        path = self.path(name)
        aad = ('bridge-v1/' + name).encode()
        if action == 'delete':
            path.unlink(missing_ok=True)
        elif action == 'save':
            if not data or len(data) > 65536:
                raise OSError('Invalid record length')
            nonce = os.urandom(12)
            self.write(path, nonce + self.cipher().encrypt(nonce, data, aad))
        elif action == 'load':
            if not self.has(name):
                return None
            raw = path.read_bytes()
            try:
                return self.cipher().decrypt(raw[:12], raw[12:], aad)
            except (InvalidTag, ValueError):
                raise OSError('Unreadable record') from None
        else:
            raise ValueError('Invalid action')

    async def pairing(self, action, room, pairing=None):
        from lan_remote import Pairing, RemoteError
        try:
            if not re.fullmatch(r'[0-9a-f]{16}', room):
                raise ValueError()
            payload = json.dumps(vars(pairing)).encode() if pairing else b''
            raw = await self.item(action, room, payload)
            if action == 'load':
                if raw is None:
                    raise RemoteError('На приставке нет ключа этой колонки. Начните сопряжение.')
                return Pairing(**json.loads(raw))
        except (OSError, ValueError, TypeError, AttributeError):
            raise RemoteError('Не удалось выполнить операцию с ключом пульта на SberBox.') from None
