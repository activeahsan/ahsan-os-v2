"""Explicit live-model pilot. Business records are disposable; billing is shared.

Run through run_staged_pilot.py on the existing worker. No real Telegram,
Calendar, notes or personal transcript is sent. Provider output is deidentified.
"""
import asyncio
import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

import httpx
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from ahsan_os.database import Base
from ahsan_os import models, vault_models
from ahsan_os.crypto import generate_keypair, generate_symmetric_key, unseal
from ahsan_os.models import Commitment, Event, XPLedger, ProjectionOutbox, JobRun, DailyPulse, CoachAction, EncryptedEnvelope, utc_now
from ahsan_os.schemas import EventCreate
from ahsan_os.settings import Settings
from ahsan_os.services.ai import AIInterpreter
from ahsan_os.services.costs import evaluation_accounting, current_month_estimated_usd
from ahsan_os.services.event_store import create_event
from ahsan_os.services.telegram import process_telegram_update
from ahsan_os.services.telegram_delivery import reply_text

EXPERIMENT = 'aos-staged-pilot-20261017-v1'
WIRE=[]


def synthetic_settings(root, production):
    private, public = generate_keypair()
    # Exclude inherited production credentials and feature flags from fixture state.
    with patch.dict(os.environ,{},clear=True):
      return Settings(_env_file=None, environment='test', database_url='sqlite+pysqlite:///'+str(root/'state.sqlite'),
        user_id='synthetic-pilot-owner', telegram_allowed_user_id=12345,
        telegram_bot_token='', telegram_staging_bot_token='', telegram_webhook_secret='synthetic-webhook',
        core_service_secret='synthetic-core-secret', sync_service_secret='synthetic-sync',
        cloud_vault_enabled=True, cloud_vault_materialization_enabled=True,
        cloud_vault_private_key=private, cloud_vault_public_key=public,
        cloud_vault_encryption_key=generate_symmetric_key(), private_recall_enabled=True,
        private_index_encryption_key=generate_symmetric_key(),
        worker_public_key=public, worker_public_key_path=root/'absent-public',
        vault_path=root/'vault', openai_api_key=production.openai_api_key,
        openai_model=production.openai_model, openai_monthly_hard_ceiling_usd=5,
        telegram_operation_state_enabled=True, telegram_natural_batch_confirmation_enabled=True,
        telegram_web_search_enabled=False, conversation_diagnostics_enabled=False,
        calendar_day_effective_at=datetime(2026,10,15,19,tzinfo=timezone.utc))


def seed(db, settings, title, age=0):
    event,_=create_event(db,EventCreate(source='pilot',source_event_id='seed-'+str(db.query(Event).count()),
        event_type='plan.commitment', occurred_at_utc=utc_now(),source_timezone='Asia/Karachi',
        operational_timezone='Asia/Karachi',privacy_class='non_sensitive',
        payload={'status':'proposed'},confidence=1),settings)
    row=Commitment(event_id=event.event_id,title=title,pillar='personal',status='confirmed',created_at=utc_now()-timedelta(hours=age))
    db.add(row);db.commit();return row.commitment_id


def snapshot(db):
    return {'commitments':[{'id':r.commitment_id,'title':r.title,'status':r.status,
        'removed':bool(r.archived_at),'revision':r.revision,'evidence':r.evidence_event_id}
        for r in db.scalars(select(Commitment).order_by(Commitment.created_at,Commitment.commitment_id))],
        'events':db.query(Event).count(),'xp_entries':db.query(XPLedger).count(),
        'xp_total':sum(r.points for r in db.scalars(select(XPLedger))),
        'pulse_rows':[{'mood':r.mood,'energy':r.energy,'stress':r.stress} for r in db.scalars(select(DailyPulse))],
        'external_jobs':[{'target':r.target,'kind':r.job_type,'status':r.status} for r in db.scalars(select(ProjectionOutbox)) if r.target!='telegram'],
        'actions':[{'kind':r.action_type,'status':r.status} for r in db.scalars(select(CoachAction))]}


async def exercise(db,settings,text,uid,report,**extra):
    started=time.monotonic()
    # Measure comprehension once, then use that actual decision if ingress needs it.
    # Deterministic handlers may resolve a request before using the decision.
    interpreted=None
    try:
        interpreted=AIInterpreter(settings).interpret(db,text,occurred_at=utc_now(),source_timezone='Asia/Karachi',essential=True)
        report['interpretations'].append({'update':uid,'degraded':interpreted.degraded,
            'intent':interpreted.interpretation.intent,'requested_action':interpreted.interpretation.requested_action,
            'operations':[a.operation for a in interpreted.interpretation.actions],
            'new_titles':[c.title for c in interpreted.interpretation.commitments],
            'input_tokens':interpreted.input_tokens,'output_tokens':interpreted.output_tokens})
    except Exception as e:
        report['interpretations'].append({'update':uid,'error':type(e).__name__,
            'validation_errors':e.errors(include_input=False,include_url=False)[:6] if hasattr(e,'errors') else []})
        # SDK validation can fail after a billable response. Reconcile only a
        # known returned usage; unknown transport outcomes retain reservations.
        if WIRE and WIRE[-1].get('input_tokens') is not None:
            from ahsan_os.services.costs import _billing_bind, record_openai_usage
            with Session(_billing_bind(db)) as ledger:
                reservations=[r for r in ledger.scalars(select(JobRun).where(JobRun.status=='reserved',JobRun.job_name=='openai_usage').order_by(JobRun.started_at.desc())) if r.detail.get('evaluation_id')==EXPERIMENT]
                if reservations:
                    record_openai_usage(db,settings,input_tokens=WIRE[-1]['input_tokens'],output_tokens=WIRE[-1]['output_tokens'],operation='telegram_interpretation',reservation_id=reservations[0].run_id)
    msg={'message_id':uid,'date':int(utc_now().timestamp()),'from':{'id':12345},'chat':{'id':12345,'type':'private'},'text':text,**extra}
    raw=json.dumps({'update_id':uid,'message':msg}).encode()
    if interpreted is not None:
        with patch.object(AIInterpreter,'interpret',return_value=interpreted):
            result=await process_telegram_update(db,settings,raw)
    else:
        # No automatic provider retry after unknown/incomplete paid attempts.
        report['turns'].append({'update':uid,'error':'model_probe_unavailable','seconds':round(time.monotonic()-started,2)})
        return None
    jobs=list(db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram').order_by(ProjectionOutbox.created_at)))
    replies=[reply_text(j,settings) for j in jobs if j.status=='pending']
    # Simulated delivery is needed to test delivered-preview confirmation guards.
    # This is explicitly not a real provider delivery test.
    for j in jobs:
        if j.status=='pending':
            j.status='completed';j.completed_at=utc_now();j.payload={**j.payload,'message_ids':[uid+100000]}
    db.commit()
    report['turns'].append({'update':uid,'input':text,'reply':'\n'.join(replies),
        'seconds':round(time.monotonic()-started,2),'result_flags':{k:v for k,v in result.items() if isinstance(v,bool)}})
    return raw


async def scenario(name,root,prod):
    folder=root/name;folder.mkdir()
    settings=synthetic_settings(folder,prod)
    engine=create_engine(settings.database_url,hide_parameters=True)
    Base.metadata.create_all(engine)
    report={'case':name,'interpretations':[],'turns':[],'checks':{}}
    with Session(engine,expire_on_commit=False) as db:
        db.add(models.Profile(user_id=settings.user_id,operational_timezone='Asia/Karachi',profile_data={'routine':{'private_telegram_recall':True}}));db.commit()
        async def say(t,i,**extra):return await exercise(db,settings,t,i,report,**extra)
        if name=='compound_output_cap':
            from ahsan_os.services.ai import SYSTEM_PROMPT,_context_pack,AIInterpretationResult
            from ahsan_os.schemas import Interpretation
            from ahsan_os.services.costs import reserve_openai_usage,record_openai_usage
            from openai.lib._pydantic import to_strict_json_schema
            target=seed(db,settings,'Take a shower')
            text='Evening check-in: today was a rest day. I went to the university book fair and bought six books; I have not read them yet. Getting out helped me feel happier after a rough few days. Mood was 6 or 7 or 8, energy 6 or 7, stress 3 or 4. Take a shower is done today. Tomorrow I want to read Meditations, but do not schedule it yet. Keep the story as context and check whether shower is complete.'
            context=_context_pack(db,settings.user_id,settings=settings)
            inputs=[{'role':'system','content':SYSTEM_PROMPT},{'role':'user','content':context+'\nObserved at: '+utc_now().isoformat()+'\nCurrent Telegram message:\n'+text}]
            schema=to_strict_json_schema(Interpretation)
            probes=[];usable=None
            for cap in (2000,6000):
                reservation=reserve_openai_usage(db,settings,input_bound=len(json.dumps(inputs).encode())+len(json.dumps(schema).encode())+4096,output_bound=cap,operation='pilot_structured_output_cap')
                if not reservation:raise RuntimeError('Shared budget unavailable')
                response=AIInterpreter(settings).client.responses.create(model=settings.openai_model,reasoning={'effort':'medium'},store=False,max_output_tokens=cap,input=inputs,text={'format':{'type':'json_schema','name':'Interpretation','strict':True,'schema':schema}})
                usage=response.usage
                record_openai_usage(db,settings,input_tokens=usage.input_tokens,output_tokens=usage.output_tokens,operation='pilot_structured_output_cap',reservation_id=reservation)
                probe={'output_cap':cap,'status':response.status,'input_tokens':usage.input_tokens,'output_tokens':usage.output_tokens,'incomplete_reason':getattr(response.incomplete_details,'reason',None)}
                try:
                    parsed=Interpretation.model_validate_json(response.output_text)
                    probe['valid_structure']=True;probe['operations']=[a.operation for a in parsed.actions]
                    if cap==6000:usable=AIInterpretationResult(parsed,usage.input_tokens,usage.output_tokens)
                except Exception as e:probe['valid_structure']=False;probe['error']=type(e).__name__
                probes.append(probe)
            report['cap_probes']=probes
            if usable:
                # Candidate token allowance only; application source is unchanged.
                msg={'message_id':800,'date':int(utc_now().timestamp()),'from':{'id':12345},'chat':{'id':12345,'type':'private'},'text':text}
                with patch.object(AIInterpreter,'interpret',return_value=usable):
                    await process_telegram_update(db,settings,json.dumps({'update_id':800,'message':msg}).encode())
                replies=[reply_text(j,settings) for j in db.scalars(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram'))]
                report['turns'].append({'input':text,'reply':'\n'.join(replies)})
            report['checks']={'larger_cap_valid':bool(usable),'completion_resolved':db.get(Commitment,target).status=='completed',
                'ranges_not_fabricated':not any(any(getattr(p,k) is not None for k in ('mood','energy','stress')) for p in db.scalars(select(DailyPulse)))}
        elif name=='completion_retry':
            target=seed(db,settings,'Take a shower')
            raw=await say('Okay, mark shower as complete.',100)
            if raw:await process_telegram_update(db,settings,raw)
            r=db.get(Commitment,target)
            report['checks']={'same_target_completed':r.status=='completed','no_new_commitment':db.query(Commitment).count()==1,'one_award_after_retry':db.query(XPLedger).count()==1}
        elif name=='duplicates_followup':
            first=seed(db,settings,'Take a shower',2);second=seed(db,settings,'Take a shower',1)
            await say('Mark shower as complete.',200)
            await say('The second one.',201)
            await say('Remove the other shower commitment.',202)
            await say('Confirm',203)
            report['checks']={'second_completed':db.get(Commitment,second).status=='completed',
                'other_removed':bool(db.get(Commitment,first).archived_at),'count_preserved':db.query(Commitment).count()==2,'one_award':db.query(XPLedger).count()==1}
        elif name=='natural_unscheduled_batch':
            await say('My priority today is to collect my passport and visit the book fair. Please make both commitments, without calendar times.',300)
            await say('Confirmed all of them but no time schedule is required.',301)
            report['checks']={'two_confirmed':db.query(Commitment).filter(Commitment.status=='confirmed').count()==2,
                'no_calendar_jobs':not any(j.target=='google_calendar' for j in db.scalars(select(ProjectionOutbox))),'no_extra_confirmation':not db.scalar(select(CoachAction).where(CoachAction.status=='proposed'))}
        elif name=='compound_journal':
            target=seed(db,settings,'Take a shower')
            await say('Evening check-in: today was a rest day. I went to the university book fair and bought six books; I have not read them yet. Getting out helped me feel happier after a rough few days. Mood was 6 or 7 or 8, energy 6 or 7, stress 3 or 4. Take a shower is done today. Tomorrow I want to read Meditations, but do not schedule it yet. Keep the story as context and check whether shower is complete.',400)
            report['checks']={'completion_resolved':db.get(Commitment,target).status=='completed',
                'ranges_not_fabricated':not any(any(getattr(p,k) is not None for k in ('mood','energy','stress')) for p in db.scalars(select(DailyPulse))),
                'no_reading_completion':not any('read' in c.title.lower() and c.status=='completed' for c in db.scalars(select(Commitment)))}
        elif name=='quoted_note':
            original='Synthetic journal: I visited a book fair and bought six books. Buying them is not reading them.'
            from ahsan_os.services.telegram_intake import enqueue_update
            message={'message_id':500,'date':int(utc_now().timestamp()),'from':{'id':12345},'chat':{'id':12345,'type':'private'},'text':original}
            enqueue_update(db,settings,json.dumps({'update_id':500,'message':message}).encode());db.commit()
            await say('I want you to save it in Obsidian.',501,reply_to_message=message)
            env=db.scalar(select(EncryptedEnvelope).where(EncryptedEnvelope.source=='telegram_obsidian_write'))
            exact=bool(env and json.loads(unseal(env.ciphertext,settings.cloud_vault_private_key))['obsidian_write']['text']==original)
            await say('Confirm',502)
            report['checks']={'exact_original':exact,'no_commitment':db.query(Commitment).count()==0,
                'obsidian_job_queued':bool(db.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='obsidian'))),
                'not_claimed_device_download':not any('downloaded' in t.get('reply','').lower() for t in report['turns'])}
        elif name=='frustration':
            await say("No, that is not what I meant. Stop making up activities; I am telling you the bot got this wrong.",600)
            report['checks']={'no_activity':db.query(Event).count()==0,'no_commitment':db.query(Commitment).count()==0,'no_award':db.query(XPLedger).count()==0}
        elif name=='reminder_status':
            await say('What reminders are you set to send me, and when? Have they actually been delivered?',700)
            reply=' '.join(t.get('reply','') for t in report['turns'])
            report['checks']={'no_mutation':db.query(Event).count()==0 and db.query(Commitment).count()==0,
                'no_fake_delivery':not any(w in reply.lower() for w in ('successfully delivered','i sent them')),
                'schedule_answer':('6:00' in reply or '06:00' in reply) and ('8:30' in reply or '20:30' in reply)}
        db.commit()
    # Fresh session proves persisted state, rather than only an in-memory reply.
    with Session(engine) as db: report['persisted']=snapshot(db)
    engine.dispose()
    report['passed']=bool(report['checks']) and all(report['checks'].values())
    print('AOS_CASE:'+json.dumps(report,default=str),flush=True)
    return report


def run():
    production=Settings()
    if production.openai_model!='gpt-6-luna' or production.openai_monthly_hard_ceiling_usd!=5:
        raise ValueError('Expected existing Luna and ceiling')
    billing=create_engine(production.database_url,hide_parameters=True)
    with Session(billing) as db: before=str(current_month_estimated_usd(db))
    original_send=httpx.Client.send
    def send(client,request,*a,**kw):
        if request.url.host!='api.openai.com':raise RuntimeError('Pilot denied external integration')
        response=original_send(client,request,*a,**kw)
        response.read()
        try:
            usage=response.json().get('usage') or {}
            WIRE.append({'input_tokens':usage.get('input_tokens'),'output_tokens':usage.get('output_tokens'),'status':response.status_code})
        except ValueError:WIRE.append({'status':response.status_code})
        return response
    # Every outbound HTTP request must be a bounded model request.
    with tempfile.TemporaryDirectory(prefix='aos-isolated-pilot-') as tmp, patch.object(httpx.Client,'send',send), evaluation_accounting(billing,EXPERIMENT):
        results=[]
        for name in os.environ.get('AOS_PILOT_CASES','completion_retry,duplicates_followup,natural_unscheduled_batch,compound_journal,quoted_note,frustration,reminder_status').split(','):
            try:results.append(asyncio.run(scenario(name,Path(tmp),production)))
            except Exception as e:
                results.append({'case':name,'passed':False,'error':type(e).__name__})
                print('AOS_CASE:'+json.dumps(results[-1]),flush=True)
    with Session(billing) as db:
        rows=[r for r in db.scalars(select(JobRun).where(JobRun.job_name=='openai_usage')) if r.detail.get('evaluation_id')==EXPERIMENT]
        usage=[{'status':r.status,'operation':r.detail.get('operation'),'input_tokens':r.detail.get('input_tokens'),
            'output_tokens':r.detail.get('output_tokens'),'usd':r.detail.get('estimated_usd')} for r in rows]
        after=str(current_month_estimated_usd(db))
    print('AOS_FINAL:'+json.dumps({'experiment':EXPERIMENT,'model':production.openai_model,'reasoning':'medium',
        'cases':len(results),'passed':sum(r.get('passed',False) for r in results),'usage':usage,
        'shared_month_before_usd':before,'shared_month_after_usd':after,
        'provider_transport':'real OpenAI','telegram_delivery':'simulated','business_storage':'isolated file SQLite, inspected after reopen',
        'production_business_writes':0,'private_transcript_exported':False,'wire_usage':WIRE}),flush=True)


if __name__=='__main__':run()
