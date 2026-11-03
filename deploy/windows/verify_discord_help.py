"""Process one recent owner-sent /help and its exact reply, with worker paused.

No scheduler, queue replay, model call or fabricated personal record. Receipts
are checked before retry; uncertain deliveries remain untouched for review.
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).parent))


def verify(manifest_path,job_id):
    from host import load
    m,state,config,key=load(manifest_path)
    if m.get('worker_enabled'):raise ValueError('Worker must remain paused')
    os.environ.update(config['worker'])
    from ahsan_os.settings import get_settings
    get_settings.cache_clear();s=get_settings()
    from sqlalchemy import create_engine,select,func
    from sqlalchemy.orm import Session,sessionmaker
    from ahsan_os.models import ProjectionOutbox,EncryptedEnvelope,Event,XPLedger,utc_now
    from ahsan_os.operational_time import ensure_aware
    from ahsan_os.services.conversation_history import decrypt_history
    from ahsan_os import worker
    engine=create_engine(s.database_url,hide_parameters=True)
    worker.SessionLocal=sessionmaker(bind=engine,expire_on_commit=False)
    worker.get_settings=lambda:s
    try:
        with Session(engine) as db:
            job=db.get(ProjectionOutbox,job_id)
            if (not job or job.user_id!=s.user_id or job.target!='discord_inbound'
                    or job.status!='pending' or utc_now()-ensure_aware(job.created_at)>timedelta(minutes=15)):
                raise ValueError('Recent pending owner help required; inspect existing receipts before retrying')
            envelope=db.get(EncryptedEnvelope,job.payload['envelope_id'])
            payload=json.loads(decrypt_history(envelope.ciphertext,s))
            if (payload.get('message') or {}).get('text')!='/help':raise ValueError('Only an actual /help request is eligible')
            before_ids=set(db.scalars(select(ProjectionOutbox.job_id)))
            before=[db.scalar(select(func.count()).select_from(t)) for t in (Event,XPLedger)]
        if not worker.process_one_job(only_job_id=job_id):raise RuntimeError('Exact inbound was not claimed')
        with Session(engine) as db:
            if db.get(ProjectionOutbox,job_id).status!='completed':raise RuntimeError('Inbound processing requires review')
            replies=list(db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.job_type=='encrypted_reply',
                ProjectionOutbox.user_id==s.user_id,ProjectionOutbox.job_id.not_in(before_ids))))
            if len(replies)!=1:raise RuntimeError('Exact reply identity unavailable')
            reply_id=replies[0].job_id
            if replies[0].payload.get('notification_channel')!='discord':raise ValueError('Reply channel mismatch')
        if not worker.process_one_job(only_job_id=reply_id):raise RuntimeError('Exact reply was not claimed')
        with Session(engine) as db:
            reply=db.get(ProjectionOutbox,reply_id)
            after=[db.scalar(select(func.count()).select_from(t)) for t in (Event,XPLedger)]
            if (reply.status!='completed' or not reply.payload.get('message_ids') or before!=after):
                raise RuntimeError('Delivery or personal-record invariants require review; do not resend')
            result={'inbound_completed':True,'reply_completed':True,'delivery_channel':reply.payload.get('delivery_channel'),
                'message_ids':reply.payload['message_ids'],'personal_events_and_xp_unchanged':True,'worker_enabled':False}
            (state/'discord-help-verification.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
            return result
    finally:engine.dispose()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',required=True,type=Path)
    p.add_argument('--job-id',required=True);a=p.parse_args()
    try:print(json.dumps(verify(a.manifest,a.job_id)))
    except Exception as exc:
        print(json.dumps({'ok':False,'category':type(exc).__name__,'worker_enabled':False}));raise SystemExit(1) from None
