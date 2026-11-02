"""Restore a complete encrypted stream only into a new, empty local database."""
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Core'))


def require_local_destination(engine):
    url = engine.url
    if engine.dialect.name != 'postgresql' or url.host != '127.0.0.1':
        raise ValueError('A loopback PostgreSQL destination is required')
    if not url.database or not url.database.startswith('ahsan_desktop_'):
        raise ValueError('A separately named desktop recovery database is required')


def restore(engine, source, key):
    from sqlalchemy import Column, MetaData, String, Table, inspect, select
    from ahsan_os import models
    from ahsan_os.database import Base
    from ahsan_os.services.cloud_backup import decode, encode
    from ahsan_os.services.stream_backup import frames, digest_file
    require_local_destination(engine)
    if inspect(engine).get_table_names(schema='public'):
        raise ValueError('Destination database must be empty; never overwrite records')
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        copied = table.to_metadata(metadata)
        for constraint in copied.foreign_key_constraints:
            constraint.deferrable = True
            constraint.initially = 'DEFERRED'
    Table('alembic_version', metadata, Column('version_num', String(32), primary_key=True))
    expected = {}
    footer = None
    current = None
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL lock_timeout='5s'")
        conn.exec_driver_sql("SET LOCAL statement_timeout='120s'")
        metadata.create_all(conn)
        for frame in frames(source, key):
            if frame['kind'] == 'table':
                current = metadata.tables.get(frame['name'])
                if current is None:
                    raise ValueError('Unknown source table; schema compatibility required')
                expected[current.name] = {}
            elif frame['kind'] == 'row':
                values = {k: decode(v) for k, v in frame['value'].items()}
                if set(values) != {c.name for c in current.columns}:
                    raise ValueError('Source column mismatch')
                conn.execute(current.insert(), values)
                actual = conn.execute(select(current).where(
                    *(c == values[c.name] for c in current.primary_key))).mappings().one()
                encoded = {k: encode(v) for k, v in actual.items()}
                if encoded != frame['value']:
                    raise ValueError('Exact typed restore readback mismatch')
                identity = json.dumps({c.name:encoded[c.name] for c in current.primary_key},
                    sort_keys=True,separators=(',',':'))
                expected[current.name][identity] = hashlib.sha256(json.dumps(encoded, sort_keys=True,
                    ensure_ascii=False, separators=(',', ':')).encode()).digest()
            else:
                footer = frame
        if footer is None or set(footer['counts']) != set(metadata.tables):
            raise ValueError('Complete compatible table inventory required')
        conn.exec_driver_sql('SET CONSTRAINTS ALL IMMEDIATE')
    # A new connection independently verifies committed rows, not session state.
    actual_counts = {}
    with engine.connect() as conn, conn.begin():
        conn.exec_driver_sql('SET TRANSACTION READ ONLY')
        for name, table in metadata.tables.items():
            verified = set()
            count = 0
            rows = conn.execution_options(stream_results=True,yield_per=32).execute(
                select(table).order_by(*table.primary_key.columns)).mappings()
            for row in rows:
                encoded={k:encode(v) for k,v in row.items()}
                identity=json.dumps({c.name:encoded[c.name] for c in table.primary_key},
                    sort_keys=True,separators=(',',':'))
                digest=hashlib.sha256(json.dumps(encoded,sort_keys=True,ensure_ascii=False,
                    separators=(',',':')).encode()).digest()
                if expected[name].get(identity)!=digest or identity in verified:
                    raise RuntimeError('Committed row verification failed; do not activate services')
                verified.add(identity)
                count += 1
            rows.close()
            if len(verified)!=len(expected[name]) or count != footer['counts'][name]:
                raise RuntimeError('Committed database verification failed; do not activate services')
            actual_counts[name] = count
    return {'source_sha256': digest_file(source), 'tables': len(actual_counts),
            'rows': sum(actual_counts.values()), 'exact_committed_readback': True,
            'production_worker_started': False}
