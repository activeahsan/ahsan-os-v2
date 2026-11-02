"""Provider-free cleanup and TLS-fail-closed checks; no real backup claimed."""
import json
import ssl
import pytest
from tools import temporary_postgres_backup as backup


def test_capture_failure_removes_exact_endpoint_and_checks_provider(monkeypatch):
    states=iter([[],[{'id':'synthetic-proxy'}],[]]);calls=[]
    monkeypatch.setattr(backup,'proxies',lambda:next(states))
    def cli(*args):
        calls.append(args)
        return json.dumps({'proxy':{'id':'synthetic-proxy','domain':'synthetic.invalid','proxyPort':1234}})
    monkeypatch.setattr(backup,'cli',cli)
    evidence={}
    with pytest.raises(ssl.SSLCertVerificationError):
        with backup.temporary_proxy(evidence):raise ssl.SSLCertVerificationError('synthetic untrusted certificate')
    assert evidence['endpoint_removed'] and evidence['removal_independently_verified']
    assert any(c[:3]==('tcp-proxy','delete','synthetic-proxy') for c in calls)


def test_unknown_create_outcome_is_reconciled_and_cleaned(monkeypatch):
    states=iter([[],[{'id':'synthetic-proxy'}],[]]);calls=[]
    monkeypatch.setattr(backup,'proxies',lambda:next(states))
    def cli(*args):
        calls.append(args)
        if args[1]=='create':raise TimeoutError('synthetic lost acknowledgement')
        return '{}'
    monkeypatch.setattr(backup,'cli',cli)
    evidence={}
    with pytest.raises(TimeoutError):
        with backup.temporary_proxy(evidence):pytest.fail('must not capture')
    assert evidence['removal_independently_verified']
    assert any(c[1]=='delete' for c in calls)


def test_existing_endpoint_is_never_replaced_or_removed(monkeypatch):
    monkeypatch.setattr(backup,'proxies',lambda:[{'id':'existing-proxy'}])
    monkeypatch.setattr(backup,'cli',lambda *args:pytest.fail('must not change networking'))
    with pytest.raises(ValueError):
        with backup.temporary_proxy({}):pytest.fail('must not capture')


def test_database_credentials_not_loaded_before_certificate_validation(monkeypatch):
    def reject(*args):raise ssl.SSLCertVerificationError('synthetic untrusted certificate')
    monkeypatch.setattr(backup,'verified_tls',reject)
    monkeypatch.setattr(backup,'variables',lambda *args:pytest.fail('credentials must not be loaded'))
    with pytest.raises(ssl.SSLCertVerificationError):
        backup.capture({'domain':'synthetic.invalid','proxyPort':1234},{})


@pytest.mark.parametrize('matching',[True,False])
def test_authenticated_certificate_requires_full_identity_and_exact_peer(monkeypatch,matching):
    import hashlib
    peer=b'synthetic public certificate'
    calls={}
    class Connection:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def settimeout(self,value):pass
        def sendall(self,value):pass
        def recv(self,value):return b'S'
        def getpeercert(self,binary_form):return peer
        def version(self):return 'TLSv1.3'
    class Context:
        verify_mode=ssl.CERT_REQUIRED
        check_hostname=True
        def load_verify_locations(self,**kwargs):calls.update(kwargs)
        def wrap_socket(self,raw,server_hostname):
            calls['hostname']=server_hostname
            return Connection()
    monkeypatch.setattr(backup.ssl,'create_default_context',Context)
    monkeypatch.setattr(backup.socket,'create_connection',lambda *a,**kw:Connection())
    expected=hashlib.sha256(peer if matching else b'different').hexdigest()
    evidence={};trust=('public root','postgres.railway.internal',expected)
    if matching:
        assert backup.verified_tls('proxy.invalid',1234,evidence,trust)=='public root'
        assert evidence['tls_verified'] and evidence['hostname_verified']
    else:
        with pytest.raises(ValueError,match='certificate mismatch'):
            backup.verified_tls('proxy.invalid',1234,evidence,trust)
        assert not evidence
    assert calls=={'cadata':'public root','hostname':'postgres.railway.internal'}
