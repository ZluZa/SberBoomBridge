"""Generate a fresh local login password. No account or network calls."""
import hashlib
import os
from pathlib import Path
import secrets
import sys
import tempfile

if __name__ == '__main__':
    if not sys.stdout.isatty():
        raise SystemExit('Run interactively in your own terminal.')
    os.umask(0o077)
    directory = Path(__file__).resolve().parents[1] / '.local'
    directory.mkdir(exist_ok=True)
    target = directory / 'panel.sha256'
    if target.exists() and input('Replace the panel password? [y/N] ') != 'y':
        raise SystemExit(1)
    token = secrets.token_urlsafe(24)
    with tempfile.NamedTemporaryFile('w', dir=directory, delete=False) as out:
        out.write(hashlib.sha256(token.encode()).hexdigest() + '\n')
    os.replace(out.name, target)
    print('Username: bridge')
    print('Password (save it now):', token)
    print('Restart Bridge to use this password.')
