#!/usr/bin/env python3
"""konputer's own address at home: https://<this computer>:8446, typed into any browser on the home network.

Carries encrypted connections to comms.py on loopback. The certificate is made here and nobody vouches for it, so a
browser warns the first time. Typed without https, the visitor is sent to the https address. Only the home address
is listened on (Tailscale has the same port on its own), and a new address from the router is picked up by itself. Login stays comms.py's job.
"""
import asyncio
import os
import re
import socket
import ssl
import subprocess

import paths

PORT = paths.home_door_port()
DIR = paths.HOME_DOOR
MAX = 128
LOOK = float(os.environ.get('HOMEDOOR_LOOK') or 20)      # seconds between looks at the home address
_open = set()


def lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(('192.0.2.1', 9))             # sends nothing, only picks the outward address
            return s.getsockname()[0]
        except OSError:
            return ''


def context() -> ssl.SSLContext:
    key, crt = DIR / 'key.pem', DIR / 'cert.pem'
    if not (key.is_file() and crt.is_file()):
        DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes',
                        '-days', '3650', '-subj', '/CN=konputer at home', '-addext', f'subjectAltName=IP:{lan_ip() or "127.0.0.1"}',
                        '-keyout', str(key), '-out', str(crt)], check=True, capture_output=True, umask=0o077)
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    c.minimum_version = ssl.TLSVersion.TLSv1_2
    c.load_cert_chain(crt, key)
    return c


async def first_byte(loop, sock) -> bytes:
    ready = loop.create_future()
    loop.add_reader(sock, lambda: ready.done() or ready.set_result(None))
    try:
        await asyncio.wait_for(ready, 10)
    finally:
        loop.remove_reader(sock)
    return sock.recv(1, socket.MSG_PEEK)


async def to_https(loop, sock, ip):
    head = await asyncio.wait_for(loop.sock_recv(sock, 4096), 10)
    m = re.match(rb'(?:GET|HEAD) (/[!-~]*) HTTP/1', head)
    path = m.group(1).decode() if m else '/'
    await loop.sock_sendall(sock, (f'HTTP/1.1 302 Found\r\nLocation: https://{ip}:{PORT}{path}\r\n'
                                   'Cache-Control: no-store\r\nContent-Length: 0\r\nConnection: close\r\n\r\n').encode())


async def pump(r, w):
    while data := await r.read(65536):
        w.write(data)
        await w.drain()


async def visit(sock, ctx, port):
    loop, ends, jobs = asyncio.get_running_loop(), [], []
    try:
        ip = sock.getsockname()[0]
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        b = await first_byte(loop, sock)
        if not b:
            return
        if b != b'\x16':                            # not a TLS hello: the address was typed without https
            await to_https(loop, sock, ip)
            return
        r = asyncio.StreamReader()
        proto = asyncio.StreamReaderProtocol(r)
        tr, _ = await loop.connect_accepted_socket(lambda: proto, sock, ssl=ctx, ssl_handshake_timeout=10)
        w = asyncio.StreamWriter(tr, proto, r, loop)
        ends.append(w)
        ur, uw = await asyncio.open_connection('127.0.0.1', port)
        ends.append(uw)
        jobs = [asyncio.create_task(pump(r, uw)), asyncio.create_task(pump(ur, w))]
        await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, ssl.SSLError, asyncio.TimeoutError):
        pass                                        # a refused warning page or a dropped line, both ordinary
    finally:
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for e in ends:
            e.close()
        if not ends:
            sock.close()


async def welcome(s, ctx, port):
    loop = asyncio.get_running_loop()
    while True:
        try:
            c, _ = await loop.sock_accept(s)
        except OSError:                             # one bad arrival, or out of files: never spin
            await asyncio.sleep(0.5)
            continue
        c.setblocking(False)
        if len(_open) >= MAX:
            c.close()
            continue
        t = asyncio.create_task(visit(c, ctx, port))
        _open.add(t)
        t.add_done_callback(_open.discard)


async def main():
    """Listen on the home address, and move along when the router hands out another."""
    ctx, port, at, s, job = context(), paths.port(), '', None, None
    while True:
        ip = lan_ip()
        if ip and ip != at:
            try:
                new = socket.create_server((ip, PORT), backlog=64)
            except OSError as e:
                print(f'cannot listen on {ip}:{PORT}: {e}', flush=True)
            else:
                if job:
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
                    s.close()
                new.setblocking(False)
                s, at, job = new, ip, asyncio.create_task(welcome(new, ctx, port))
                print(f'home door on {ip}:{PORT}, to 127.0.0.1:{port}', flush=True)
        await asyncio.sleep(LOOK)


if __name__ == '__main__':
    asyncio.run(main())
