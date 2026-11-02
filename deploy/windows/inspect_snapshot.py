"""Authenticate a recovery stream and emit metadata only, never private records."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Core'))


def inspect(source, key_file):
    from ahsan_os.crypto import read_key
    from ahsan_os.services.cloud_backup import decode
    from ahsan_os.services.stream_backup import frames, digest_file
    key = read_key(key_file)
    current = None
    newest = {}
    queue = Counter()
    blocked = []
    heads = []
    footer = None
    for frame in frames(source, key):
        if frame['kind'] == 'table':
            current = frame['name']
        elif frame['kind'] == 'row':
            row = {k: decode(v) for k, v in frame['value'].items()}
            for field in ('created_at', 'updated_at', 'occurred_at_utc', 'operational_date'):
                value = row.get(field)
                if hasattr(value, 'isoformat'):
                    label = current + '.' + field
                    newest[label] = max(newest.get(label, ''), value.isoformat())
            if current == 'alembic_version':
                heads.append(row['version_num'])
            if current == 'projection_outbox':
                queue[(row['target'], row['status'])] += 1
                if row['target'] == 'telegram_inbound' and row['status'] == 'blocked':
                    blocked.append({'id_prefix': row['job_id'][:8], 'status': 'blocked'})
        else:
            footer = frame
    if footer is None:
        raise ValueError('Complete authenticated footer required')
    return {'sha256': digest_file(source), 'authenticated_footer': True,
            'table_counts': footer['counts'], 'migration_heads': heads,
            'latest_timestamps': newest, 'blocked_inbound': blocked,
            'queue_counts': [{'target': t, 'status': s, 'count': n}
                             for (t, s), n in sorted(queue.items())]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--key-file', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(args.source, args.key_file), indent=2))
    except Exception as exc:
        print(json.dumps({'verified': False, 'failure_category': type(exc).__name__}))
        raise SystemExit(1) from None
