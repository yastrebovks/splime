"""Controlled resolver/socket responses; no external requests or weights."""
import io
import socket
import time
import pytest
from spl.personal.model_catalog import ModelError
from spl.personal.model_transport import HTTPTransport,MAX_DNS_ROWS


def rows(count):
    return [(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.'+str(i//254)+'.'+str(i%254+1),443)) for i in range(count)]


def test_cdn_pool_above_sixteen_is_public_and_every_row_is_checked(monkeypatch):
    answers=rows(18)
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:answers)
    transport=HTTPTransport();observations=[];transport.observer=observations.append
    assert transport.addresses('us.aws.cdn.hf.co',443)==answers
    assert observations[-1]=={'kind':'dns','host':'us.aws.cdn.hf.co','rows':18}
    # A disallowed row after the old cutoff must still reject the entire answer.
    answers[-1]=(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))
    with pytest.raises(ModelError,match='^source_address_denied$'):transport.addresses('us.aws.cdn.hf.co',443)


@pytest.mark.parametrize('address',['127.0.0.1','10.0.0.1','169.254.169.254','::1','::ffff:192.168.0.1','fe80::1%en0'])
def test_private_mapped_scoped_and_mixed_dns_remain_denied(monkeypatch,address):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:rows(17)+[(socket.AF_INET6,socket.SOCK_STREAM,6,'',(address,443))])
    with pytest.raises(ModelError,match='^source_address_denied$'):HTTPTransport().addresses('huggingface.co',443)


def test_dns_failure_and_processing_limit_have_separate_diagnostics(monkeypatch):
    def failed(*a,**kw):raise socket.gaierror('controlled lookup failure')
    monkeypatch.setattr(socket,'getaddrinfo',failed)
    with pytest.raises(ModelError,match='^source_dns_failed$'):HTTPTransport().addresses('huggingface.co',443)
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:rows(MAX_DNS_ROWS+1))
    with pytest.raises(ModelError,match='^source_dns_limit$'):HTTPTransport().addresses('huggingface.co',443)
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[])
    with pytest.raises(ModelError,match='^source_dns_failed$'):HTTPTransport().addresses('huggingface.co',443)


def test_dns_timeout_is_distinct_and_owned_resolver_can_be_joined(monkeypatch):
    import spl.personal.model_transport as module
    class SlowResolver:
        def __init__(self,**kwargs):self.joined=[]
        def start(self):pass
        def join(self,timeout=None):self.joined.append(timeout)
        def is_alive(self):return True
    monkeypatch.setattr(module,'Thread',SlowResolver)
    transport=HTTPTransport()
    with pytest.raises(ModelError,match='^source_dns_timeout$'):transport.addresses('huggingface.co',443)
    transport.wait_owned();assert transport.resolver.joined==[2,None]


def test_actual_peer_is_pinned_and_mismatch_closes_connection(monkeypatch):
    class Sock:
        closed=False
        def settimeout(self,value):pass
        def connect(self,address):assert address==('8.8.0.1',443)
        def getpeername(self):return ('8.8.8.8',443)
        def close(self):self.closed=True
    sock=Sock();transport=HTTPTransport()
    monkeypatch.setattr(transport,'addresses',lambda *a:rows(18))
    monkeypatch.setattr(socket,'socket',lambda *a:sock)
    with pytest.raises(ModelError,match='^source_connection_address_mismatch$'):transport._connect('https','huggingface.co',443,1)
    assert sock.closed


def test_connection_loss_is_distinct_from_dns_and_retains_phase(monkeypatch):
    transport=HTTPTransport();observations=[];transport.observer=observations.append
    def fail(*a):raise ConnectionResetError('controlled connection loss')
    monkeypatch.setattr(transport,'_connect',fail)
    with pytest.raises(ModelError,match='^transfer_io$'):transport.open('https://huggingface.co/model',0,None,lambda n:None,deadline=time.monotonic()+2)
    assert observations[-1]['kind']=='transport_error' and observations[-1]['phase']=='connect'


def test_redirect_allowlist_is_checked_before_successor_connection(monkeypatch):
    class Sock:
        def getpeername(self):return ('8.8.8.8',443)
        def sendall(self,data):pass
        def makefile(self,*a,**kw):return io.BytesIO(b'HTTP/1.1 302 Found\r\nLocation: https://private.example/model\r\n\r\n')
        def close(self):pass
    calls=[];transport=HTTPTransport()
    monkeypatch.setattr(transport,'_connect',lambda *a:(calls.append(a) or Sock()))
    with pytest.raises(ModelError,match='^source_denied$'):transport.open('https://huggingface.co/model',0,None,lambda n:None,deadline=time.monotonic()+2)
    assert len(calls)==1
