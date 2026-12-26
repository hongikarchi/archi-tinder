"""How long does the server keep an idle connection? CloudFront uses one again for up to 5 s.

    python keepalive.py host:port ...
"""
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

REQUEST = b'GET /api/v1/meta/roles/ HTTP/1.1\r\nHost: api\r\n\r\n'


def idle(address):
    host, port = address.split(':')
    with socket.create_connection((host, int(port)), timeout=10) as sock:
        sock.sendall(REQUEST)
        first = sock.recv(65536)
        while b'\r\n\r\n' not in first:
            first += sock.recv(65536)
        time.sleep(.3)
        sock.setblocking(False)
        try:   # the rest of the body
            sock.recv(65536)
        except BlockingIOError:
            pass
        sock.settimeout(8)
        began = time.monotonic()
        try:
            closed = sock.recv(1) == b''
        except TimeoutError:
            closed = False
        waited = time.monotonic() - began + .3
        if closed:
            return f'{address}: closed by the server after {waited:.1f} s idle'
        sock.settimeout(10)
        sock.sendall(REQUEST)
        return f'{address}: open after {waited:.1f} s idle, next request on it: {sock.recv(65536).splitlines()[0].decode()}'


with ThreadPoolExecutor() as pool:
    print('\n'.join(pool.map(idle, sys.argv[1:])))
