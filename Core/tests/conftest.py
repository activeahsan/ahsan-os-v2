from __future__ import annotations

import os
import socket

# Import-time database construction must never select the developer's .env.
os.environ['DATABASE_URL'] = 'sqlite+pysqlite:///:memory:'
os.environ['ENVIRONMENT'] = 'test'
from ahsan_os.settings import Settings
Settings.model_config = {**Settings.model_config, 'env_file': None}

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ahsan_os.database import Base, build_engine
from ahsan_os import models  # noqa: F401
from ahsan_os.settings import Settings


@pytest.fixture(autouse=True)
def deny_external_network(monkeypatch, request):
    """Tests must replace providers explicitly; no accidental billable calls."""
    from contextvars import ContextVar
    pairing = ContextVar('stdlib_socketpair', default=False)
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_connection = socket.create_connection
    original_pair = socket.socketpair
    original_lookup = socket.getaddrinfo
    allowed_ports = set()
    if 'pg_engine' in request.fixturenames and os.getenv('AHSAN_REPAIR_TEST_POSTGRES_URL'):
        from sqlalchemy.engine import make_url
        target = make_url(os.environ['AHSAN_REPAIR_TEST_POSTGRES_URL'])
        if target.host in {'127.0.0.1','localhost'} and target.database == 'ahsan_repair_synthetic':
            allowed_ports.add(target.port or 5432)
    # Existing synthetic HTTP-server tests use ephemeral loopback ports only.
    local_http = request.node.get_closest_marker('loopback_http') is not None
    def local_address(address):
        return (isinstance(address,tuple) and address[0] in {'127.0.0.1','::1','localhost'}
                and (pairing.get() or local_http or address[1] in allowed_ports))
    def denied(*args, **kwargs):
        # Windows implements asyncio's internal self-pipe using TCP socketpair.
        if len(args) > 1 and local_address(args[1]):
            return original_connect(*args, **kwargs)
        raise RuntimeError('Network is disabled in isolated tests')
    def guarded_connect_ex(sock,address):
        if local_address(address):return original_connect_ex(sock,address)
        raise RuntimeError('Network is disabled in isolated tests')
    def guarded_connection(address,*args,**kwargs):
        if local_address(address):return original_connection(address,*args,**kwargs)
        raise RuntimeError('Network is disabled in isolated tests')
    def guarded_lookup(host,port,*args,**kwargs):
        if local_address((host,port)):
            return original_lookup(host,port,*args,**kwargs)
        raise RuntimeError('External DNS is disabled in isolated tests')
    def denied_datagram(*args,**kwargs):
        raise RuntimeError('Datagrams are disabled in isolated tests')
    def local_pair(*args, **kwargs):
        token = pairing.set(True)
        try:
            return original_pair(*args, **kwargs)
        finally:
            pairing.reset(token)
    monkeypatch.setattr(socket, 'socketpair', local_pair)
    monkeypatch.setattr(socket.socket, 'connect', denied)
    monkeypatch.setattr(socket.socket, 'connect_ex', guarded_connect_ex)
    monkeypatch.setattr(socket, 'create_connection', guarded_connection)
    monkeypatch.setattr(socket, 'getaddrinfo', guarded_lookup)
    monkeypatch.setattr(socket.socket, 'sendto', denied_datagram)


@pytest.fixture()
def session() -> Session:
    engine = build_engine("sqlite+pysqlite:///:memory:")
    # Ensure one in-memory database is reused across all connections in a test.
    engine.dispose()
    from sqlalchemy import create_engine

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as value:
        yield value


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        database_url="sqlite+pysqlite:///:memory:",
        telegram_allowed_user_id=12345,
        telegram_webhook_secret="webhook-secret",
        telegram_staging_bot_token="staging-token",
        core_service_secret="core-secret",
        sync_service_secret="sync-secret",
        health_ingest_secret="health-secret",
        sheets_webhook_secret="sheets-secret",
        vault_path=tmp_path / "vault",
        worker_public_key_path=tmp_path / "keys" / "public.key",
        worker_private_key_path=tmp_path / "keys" / "private.key",
        openai_api_key="",
    )
