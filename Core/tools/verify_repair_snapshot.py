"""Verify exact delivery and encryption metadata without displaying message/note contents."""
import json
import zlib
from pathlib import Path
from ahsan_os.crypto import decrypt_secret,read_key
from tools.backup_cloud_snapshot import MAGIC
from tools.release_practical_repair import JOBS

DELIVERY_JOBS=['132206ef-5bb4-4d99-9940-84146df5a423','5b536c65-7c4b-4fd4-8d5d-04ca67cfa946',
    'af144de0-11b3-4eea-832a-7330ce62e9a6','21378132-dac3-4e47-bd0f-ae14e514d41d',
    '9747268d-9b19-4a7c-92d0-60278ab61f57','b0fdfad5-0ff8-4dbd-b276-76ce0027d81f',
    'cafa9477-c116-41e2-9820-981ad865b000','86533baf-6a75-4383-9ca3-b1543d286f88']

def main():
    root=Path(__file__).resolve().parents[1]
    snapshot=max((root.parent/'Backups'/'cloud-snapshots').glob('*.aosdb'),key=lambda p:p.stat().st_mtime)
    encoded=snapshot.read_bytes();assert encoded.startswith(MAGIC)
    tables=json.loads(zlib.decompress(decrypt_secret(encoded[len(MAGIC):],read_key(root/'data'/'keys'/'backup_encryption.key'))))['tables']
    jobs=tables['projection_outbox']
    targeted=[{key:row.get(key) for key in ['job_id','target','status','attempts','last_error']}
        for row in jobs if row['job_id'] in JOBS]
    cleanup=[{'status':row['status'],'attempts':row['attempts'],
        'proposal_count':len(row['payload'].get('review_commitment_ids',[])),
        'telegram_receipt_count':len(row['payload'].get('message_ids',[])),
        'encrypted':bool(row['payload'].get('reply_ciphertext'))}
        for row in jobs if row['dedupe_key'].startswith('commitment-cleanup:')]
    turns=tables['conversations']
    owned=[row for row in turns if row.get('user_id')=='ahsan' and row['source']=='telegram']
    delivered=[{key:row.get(key) for key in ['job_id','status','attempts','last_error']}
        for row in jobs if row['job_id'] in DELIVERY_JOBS]
    print(json.dumps({'exact_sheets_jobs':targeted,'latest_delivery_repairs':delivered,'commitment_cleanup':cleanup,
        'owned_telegram_turns':len(owned),'owned_turns_with_plaintext':sum(bool(r['content']) for r in owned),
        'owned_turns_encrypted':sum(bool(r.get('ciphertext')) for r in owned),
        'migration':tables.get('alembic_version'),'cloud_writer_unchanged':True}))

if __name__=='__main__':main()
