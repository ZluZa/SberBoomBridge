"""Opt-in HTTPS on a specific home IPv4 address. Run in Debian."""
import ipaddress
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1] / '.local'
PRIVATE = tuple(map(ipaddress.IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def home_interface(value):
    iface = ipaddress.IPv4Interface(value)
    net = iface.network
    if not (24 <= net.prefixlen <= 30 and any(net.subnet_of(n) for n in PRIVATE)
            and iface.ip not in (net.network_address, net.broadcast_address)):
        raise ValueError('Specify a private host address with prefix /24 to /30')
    return iface


def allowed(iface, remote):
    try:
        addr = ipaddress.IPv4Address(remote)
    except ValueError:
        return False
    return addr in iface.network and addr not in (iface.network.network_address,
                                                 iface.network.broadcast_address)


def tls_context(path):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(path / 'cert.pem', path / 'key.pem')
    return ctx


def configure(value, root=ROOT):
    root.mkdir(exist_ok=True, mode=0o700)
    config = root / 'lan.conf'
    if value == 'off':
        config.unlink(missing_ok=True)
        print('LAN disabled on next restart')
        return
    iface = home_interface(value)
    path = root / ('tls-' + str(iface.ip))
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            d = Path(tmp)
            subprocess.run(['openssl','req','-x509','-newkey','ec','-pkeyopt',
                            'ec_paramgen_curve:prime256v1','-nodes','-sha256','-days','365',
                            '-subj','/CN=SberBox Bridge','-addext',f'subjectAltName=IP:{iface.ip}',
                            '-addext','basicConstraints=critical,CA:FALSE',
                            '-addext','extendedKeyUsage=serverAuth',
                            '-keyout',str(d/'key.pem'),'-out',str(d/'cert.pem')], check=True)
            tls_context(d)
            d.rename(path)
    tls_context(path)
    subprocess.run(['openssl','x509','-in',str(path/'cert.pem'),'-checkend','0',
                    '-noout','-fingerprint','-sha256','-enddate'],check=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=root, delete=False) as out:
        out.write(str(iface) + '\n')
    os.replace(out.name, config)
    print(f'HTTPS enabled on {iface.ip} after restart')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python3 android/lan.py ADDRESS/PREFIX | off')
    os.umask(0o077)
    configure(sys.argv[1])
