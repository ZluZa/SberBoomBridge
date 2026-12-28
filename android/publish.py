"""Publish the single RAOP service supplied by Shairport on the configured LAN."""
import os
import signal
import socket
import sys
import threading
from pathlib import Path

from zeroconf import Zeroconf, ServiceInfo, IPVersion
from android.lan import home_interface


def record(ip, name, kind, port, *properties):
    if kind.rstrip('.') != '_raop._tcp' or port != '7125':
        raise ValueError('Unexpected receiver')
    service = '_raop._tcp.local.'
    return ServiceInfo(service, name+'.'+service, addresses=[socket.inet_aton(ip)],
                       port=int(port), properties=dict(p.split('=',1) for p in properties if '=' in p),
                       server='sberbox-bridge.local.')


def main():
    conf = Path(__file__).resolve().parents[1]/'.local'/'lan.conf'
    ip = str(home_interface(conf.read_text().strip()).ip)
    info = record(ip, *sys.argv[1:])
    stop = threading.Event()
    parent = os.getppid()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    with Zeroconf(interfaces=[ip], ip_version=IPVersion.V4Only) as zc:
        zc.register_service(info)
        ready = Path(os.environ['BRIDGE_RAOP_READY'])
        try:
            ready.touch(mode=0o600)
            while not stop.wait(1) and os.getppid() == parent and parent != 1:
                pass
        finally:
            ready.unlink(missing_ok=True)
            zc.unregister_service(info)


if __name__ == '__main__':
    main()
