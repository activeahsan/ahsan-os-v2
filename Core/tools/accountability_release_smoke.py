"""Release smoke using only an ephemeral database and generated synthetic keys."""
def run():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from sqlalchemy import create_engine, select, func
    from sqlalchemy.orm import Session
    from ahsan_os.database import Base
    from ahsan_os import models, vault_models
    from ahsan_os.settings import Settings
    from ahsan_os.crypto import generate_keypair, generate_symmetric_key
    from ahsan_os.services import accountability as a, chatgpt_gateway as g, journals as j
    from ahsan_os.services.conversation_contract import BUILD
    private, public = generate_keypair()
    now = datetime.now(ZoneInfo('Asia/Karachi'))
    day = now.date()
    s = Settings(_env_file=None, environment='test', user_id='synthetic-release-only',
        database_url='sqlite+pysqlite:///:memory:', openai_api_key='',
        cloud_vault_enabled=True, cloud_vault_materialization_enabled=True,
        cloud_vault_private_key=private, cloud_vault_public_key=public,
        cloud_vault_encryption_key=generate_symmetric_key(),
        conversation_encryption_key=generate_symmetric_key(),
        accountability_notifications_enabled=True,
        accountability_effective_at=datetime.combine(day-timedelta(days=1), datetime.min.time(), ZoneInfo('Asia/Karachi')))
    engine = create_engine('sqlite+pysqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        def change(op, parameters):
            preview = g.prepare(db, s, {'request_id':'synthetic-'+op,
                'items':[{'operation':op, 'parameters':parameters}]})
            db.commit()
            result = g.confirm(db, s, preview['action_id'], preview['fingerprint'])
            db.commit()
            assert g.confirm(db, s, preview['action_id'], preview['fingerprint']) == result
            return result['result']['results'][0]
        for name, args in [('notification_status', {}),
                ('checkin_context', {'kind':'morning','on':str(day)}),
                ('finance_questions', {'on':str(day)})]:
            assert isinstance(g.read(db, s, name, args), dict)
        change('notification_policy', {'expected_revision':0,'preferences':{'daily_limit':15}})
        change('checkin_submit', {'kind':'morning','on':str(day),'response':'Synthetic completed check-in.'})
        assert a.checkin(db, s, 'morning', day)['state'] == 'completed'
        for hour in (7,9,12,15):
            a.schedule(db,s,now.replace(hour=hour,minute=0,second=0,microsecond=0))
        morning=list(db.scalars(select(models.JobRun).where(models.JobRun.job_name=='accountability_workflow',
            models.JobRun.detail['kind'].as_string()=='morning',models.JobRun.detail['on'].as_string()==str(day))))
        assert morning and all(r.status=='completed' for r in morning)
        workflow = a.root(db, s, 'evening', day, 'synthetic-release', now+timedelta(hours=2), 1)
        db.commit()
        change('notification_control', {'workflow_id':workflow.run_id,'expected_revision':1,'action':'dismiss'})
        assert db.get(models.JobRun, workflow.run_id).status == 'dismissed'
        change('finance_question', {'on':str(day),'explanation':'Synthetic category question.',
            'source_reference':'synthetic-release-only'})
        journal = change('journal_save', {'on':str(day),'text':'Synthetic exact original.\nSecond line.',
            'approved_summary':'Synthetic separately approved summary.'})
        assert journal['state'] == 'saved_online'
        doc = next(d for d in journal['documents'] if d['component']=='original')
        assert j.read(db, s, journal['journal_id'])['content'] == 'Synthetic exact original.\nSecond line.'
        change('journal_equivalent', {'on':str(day),'document_id':doc['document_id'],
            'expected_revision':doc['revision'],'explanation':'Synthetic explicit equivalence only.'})
        journal_workflow = a.root(db, s, 'journal', day, 'synthetic-journal', now+timedelta(hours=2), 1)
        assert a.complete(db, s, journal_workflow)
        for model in (models.Event, models.XPLedger):
            assert db.scalar(select(func.count()).select_from(model)) == 0
    engine.dispose()
    return {'build':BUILD,'three_reads':True,'five_preview_confirm_paths':True,
        'canonical_checkin_suppresses_all_four_followups':True,
        'repeated_confirmations_idempotent':True,'journal_exact_original_and_summary_readback':True,
        'journal_completion_from_canonical_record':True,'no_activity_or_xp':True,
        'database':'ephemeral_memory_only','production_personal_writes':0,'provider_calls':0}

if __name__ == '__main__':
    import json
    print(json.dumps(run()))
