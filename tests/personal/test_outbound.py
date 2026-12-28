from contextlib import contextmanager
from socketserver import TCPServer, StreamRequestHandler
from threading import Thread
from urllib.parse import urlsplit
import pytest

from spl.personal import outbound
from .test_local_python import python_service,PythonFailure


@contextmanager
def proxy(response=0):
    records=[]
    class Handler(StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(3)
            if self.rfile.read(3)!=b'\x05\x01\x00':return
            self.wfile.write(bytes([5,response]))
            if response:return
            if self.rfile.read(4)!=b'\x05\x01\x00\x03':return
            n=self.rfile.read(1)[0]
            records.append((self.rfile.read(n),int.from_bytes(self.rfile.read(2),'big')))
            self.wfile.write(b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
    with TCPServer(('127.0.0.1',0),Handler) as srv:
        thread=Thread(target=srv.serve_forever,kwargs={'poll_interval':.02})
        thread.start()
        try:yield srv.server_address[1],records
        finally:srv.shutdown();thread.join()


def test_proxy(python_service):
    s=python_service.service
    with proxy() as (port,records):
        cfg=dict(outbound.DEFAULT,enabled=True,port=port)
        assert outbound.settings(s.store,dict(cfg,action='test'))['reachable']
        assert not outbound.settings(s.store)['enabled'] and not records
        outbound.settings(s.store,dict(cfg,action='save'))
        with pytest.raises(PythonFailure):outbound.settings(s.store,dict(cfg,action='save'))
        for host in ('127.0.0.1','localhost','[::1]'):
            conn=outbound.connection(s.store,urlsplit('http://'+host+':8345'),1)
            assert conn._create_connection is outbound.socket.create_connection
        conn,_=s.chats._connection({'base_url':'https://unresolvable.invalid:8432/v1'})
        with pytest.raises(OSError):conn.connect()
        assert records==[(b'unresolvable.invalid',8432)]  # No destination DNS. TLS handshake was required.
    with pytest.raises(OSError):conn.connect()
    assert outbound.settings(s.store,dict(cfg,enabled=False,action='save',revision=1))['enabled'] is False


def test_denied(python_service):
    store=python_service.service.store
    for bad in ({'port':0},{'port':True},{'port':65536},{'host':'10.0.0.1'},{'host':'127.0.0.1:80'},{'enabled':'yes'}):
        with pytest.raises(PythonFailure):outbound.settings(store,dict(outbound.DEFAULT,action='save',**bad))
    with proxy(2) as (port,_):
        with pytest.raises(PythonFailure,match='proxy_unavailable'):
            outbound.settings(store,dict(outbound.DEFAULT,action='test',port=port))
