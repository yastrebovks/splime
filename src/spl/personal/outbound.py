"""Per-home SOCKS5 for external model and tool connections.

A connector belongs to a single HTTPConnection. TLS (including SNI and certificate
validation) remains with http.client. Never change the process socket or environment.
"""
import http.client
import ipaddress
import socket
import time

from .database import decode, encode
from .local_python.service import PythonFailure

DEFAULT = dict(enabled=False, host='127.0.0.1', port=1080, revision=0)


def loopback(host):
    if host.lower().rstrip('.')=='localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def settings(store, change=None):
    if change is not None:
        if (not isinstance(change,dict) or set(change)!=set(DEFAULT)|{'action'}
                or change['action'] not in ('save','test')
                or change['host'] not in ('127.0.0.1','::1')
                or type(change['enabled']) is not bool or type(change['revision']) is not int
                or type(change['port']) is not int or not 1<=change['port']<=65535):
            raise PythonFailure('proxy_invalid',422,'Choose a local address and a port from 1 to 65535.')
        if change['action']=='test':
            try:
                with _handshake(change, time.monotonic()+3):
                    return {'reachable':True}
            except OSError:
                raise PythonFailure('proxy_unavailable',409,'No SOCKS5 response. Check the port and authentication mode.') from None
    with store.transaction() as conn:
        row = conn.execute("SELECT body FROM experience WHERE id='network.proxy'").fetchone()
        state = decode(row[0]) if row else DEFAULT.copy()
        if change is not None:
            if state['revision']!=change['revision']:
                raise PythonFailure('proxy_changed',409,'Proxy settings changed in another tab. Reload before saving.')
            state = {k:change[k] for k in DEFAULT}
            state['revision'] += 1
            conn.execute("INSERT INTO experience VALUES('network.proxy',?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",(encode(state),))
        return state


def _timeout(end):
    left=end-time.monotonic()
    if left<=0:
        raise TimeoutError('SOCKS5 handshake timed out')
    return left


def _receive(sock, size, end):
    buf=bytearray()
    while len(buf)<size:
        sock.settimeout(_timeout(end))
        data=sock.recv(size-len(buf))
        if not data:
            raise OSError('SOCKS5 closed')
        buf.extend(data)
    return bytes(buf)


def _handshake(proxy, end):
    sock = socket.create_connection((proxy['host'],proxy['port']),_timeout(end))
    ok=False
    try:
        sock.sendall(b'\x05\x01\x00')
        if _receive(sock,2,end)!=b'\x05\x00':
            raise OSError('Local SOCKS5 without authentication required')
        ok=True
        return sock
    finally:
        if not ok:
            sock.close()


def tunnel(proxy, address, timeout, source_address=None):
    host,port=address
    try:
        ip=ipaddress.ip_address(host)
    except ValueError:
        raw=host.encode('idna')
        if not 0<len(raw)<=255:
            raise OSError('Invalid domain')
        target=b'\x03'+bytes([len(raw)])+raw
    else:
        target=(b'\x01' if ip.version==4 else b'\x04')+ip.packed
    end=time.monotonic()+timeout
    sock=_handshake(proxy,end)
    ok=False
    try:
        sock.sendall(b'\x05\x01\x00'+target+port.to_bytes(2,'big'))
        header=_receive(sock,4,end)
        if header[:3]!=b'\x05\x00\x00' or header[3] not in (1,3,4):
            raise OSError('SOCKS5 connection refused')
        size=_receive(sock,1,end)[0] if header[3]==3 else {1:4,4:16}[header[3]]
        _receive(sock,size+2,end)
        sock.settimeout(timeout)
        ok=True
        return sock
    finally:
        if not ok:
            sock.close()


def connection(store, url, seconds):
    if url.scheme=='https':
        from spl._http import verified_https_context
        conn=http.client.HTTPSConnection(url.hostname,url.port,timeout=seconds,context=verified_https_context())
    else:
        if not loopback(url.hostname):
            raise OSError('TLS required')
        conn=http.client.HTTPConnection(url.hostname,url.port,timeout=seconds)
    # No profile means the default direct transport. For a live profile a
    # policy read failure must propagate, never fall back to a direct route.
    if store is not None and not loopback(url.hostname):
        cfg=settings(store)
        if cfg['enabled']:
            from functools import partial
            conn._create_connection=partial(tunnel,cfg)
    return conn
