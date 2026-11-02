"""Real installed SDK with synthetic HTTP transport; no paid model/network calls."""
from datetime import datetime,timezone
import json
import pytest
import httpx2
from openai import OpenAI
from sqlalchemy import select
from ahsan_os.models import JobRun,Event,Commitment
from ahsan_os.schemas import Interpretation
from ahsan_os.services.ai import AIInterpreter,InterpretationUnavailable
from test_postgres_repair import pg_engine


def client_for(body,seen):
    def handle(request):
        seen.append(json.loads(request.content))
        return httpx2.Response(200,json=body,headers={'x-request-id':'synthetic-request'})
    return OpenAI(api_key='synthetic-not-a-real-key',base_url='https://synthetic.invalid/v1',max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handle)))


def response(text,status='completed',usage=True):
    return {'id':'resp_synthetic','object':'response','created_at':1792411200,'model':'synthetic-model',
        'status':status,'error':None,'incomplete_details':{'reason':'max_output_tokens'} if status=='incomplete' else None,
        'output':[{'id':'msg_synthetic','type':'message','role':'assistant','status':'completed','content':[
            {'type':'output_text','text':text,'annotations':[],'logprobs':[]}]}],
        'usage':{'input_tokens':17,'output_tokens':31,'total_tokens':48,
            'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':12}} if usage else None}


@pytest.mark.parametrize('status,usage,category',[
    ('completed',True,'interpretation_structure_invalid'),
    ('incomplete',True,'interpretation_output_limit'),
    ('incomplete',False,'interpretation_output_limit'),
])
def test_invalid_model_json_settles_only_known_usage_before_validation(session,settings,status,usage,category):
    seen=[];client=client_for(response('{"event_type":',status,usage),seen)
    interpreter=AIInterpreter(settings);interpreter.client=client
    try:
        with pytest.raises(InterpretationUnavailable) as exc:
            interpreter.interpret(session,'An ordinary synthetic update.',occurred_at=datetime.now(timezone.utc),source_timezone='Asia/Karachi')
        assert exc.value.failure_category==category
        session.rollback()
        row=session.scalar(select(JobRun).where(JobRun.job_name=='openai_usage'))
        assert row.status==('completed' if usage else 'reserved')
        if usage:assert (row.detail['input_tokens'],row.detail['output_tokens'])==(17,31)
        assert session.query(Event).count()==0 and session.query(Commitment).count()==0
        assert len(seen)==1 and seen[0]['reasoning']=={'effort':'medium'}
        assert seen[0]['max_output_tokens']==2000 and seen[0]['store'] is False
    finally:client.close()


def test_success_records_usage_exactly_once_using_real_sdk_parser(session,settings):
    text=Interpretation(event_type='casual.message',intent='chat',privacy_class='non_sensitive',assistant_reply='Hello.').model_dump_json()
    seen=[];client=client_for(response(text),seen);interpreter=AIInterpreter(settings);interpreter.client=client
    try:
        result=interpreter.interpret(session,'A synthetic greeting.',occurred_at=datetime.now(timezone.utc),source_timezone='Asia/Karachi')
        assert result.interpretation.assistant_reply=='Hello.'
        rows=list(session.scalars(select(JobRun).where(JobRun.job_name=='openai_usage')))
        assert len(rows)==1 and rows[0].status=='completed'
        assert len(seen)==1 and result.output_tokens==31
    finally:client.close()


def test_malformed_usage_does_not_release_unknown_reservation(session,settings):
    body=response('{"event_type":','incomplete')
    body['usage']={'input_tokens':'17','output_tokens':31}
    client=client_for(body,[]);interpreter=AIInterpreter(settings);interpreter.client=client
    try:
        with pytest.raises(InterpretationUnavailable):interpreter.interpret(session,'A synthetic update.',occurred_at=datetime.now(timezone.utc),source_timezone='Asia/Karachi')
        session.rollback()
        assert session.scalar(select(JobRun).where(JobRun.job_name=='openai_usage')).status=='reserved'
    finally:client.close()


@pytest.mark.asyncio
async def test_actual_ingress_returns_failure_receipt_without_fabricated_save(pg_engine,settings,monkeypatch):
    from ahsan_os.crypto import generate_keypair
    from ahsan_os.models import ProjectionOutbox
    from ahsan_os.services.telegram import process_telegram_update
    from ahsan_os.services.telegram_delivery import reply_text
    from test_long_message_receipts import update
    from sqlalchemy.orm import Session
    session=Session(pg_engine,expire_on_commit=False)
    settings.openai_api_key='synthetic-test-only'
    _,settings.worker_public_key=generate_keypair()
    seen=[];client=client_for(response('{"event_type":','incomplete'),seen)
    monkeypatch.setattr('ahsan_os.services.ai.OpenAI',lambda **kwargs:client)
    try:
        try:result=await process_telegram_update(session,settings,json.dumps(update()).encode())
        except Exception:
            categories=[r.detail.get('failure_category') for r in session.scalars(select(JobRun)) if r.detail.get('failure_category')]
            raise AssertionError('Sanitized ingress failure categories: '+str(categories)) from None
        assert result['processing_unavailable']
        job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.target=='telegram').order_by(ProjectionOutbox.created_at.desc()))
        text=reply_text(job,settings)
        assert 'saved' not in text.lower() or 'not' in text.lower() or 'earlier' in text.lower()
        assert session.query(Event).count()==0 and session.query(Commitment).count()==0
        row=session.scalar(select(JobRun).where(JobRun.job_name=='openai_usage'))
        assert row.status=='completed' and row.detail['output_tokens']==31 and len(seen)==1
    finally:client.close();session.close()
