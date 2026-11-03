"""Owner/message-bound voice receipts; no audio, transcript or file token in metadata."""
import re
import uuid
from ..models import JobRun,utc_now
from .message_channel import channel,source_name


def identity(settings,message_id):
    prefix='ahsan-discord-voice' if channel()=='discord' else 'ahsan-voice'
    return str(uuid.uuid5(uuid.NAMESPACE_URL,f'{prefix}:{settings.user_id}:{message_id}'))


def update(session,settings,message,source_id,stage,category=None):
    message_id=message.get('message_id')
    if type(message_id) is not int:return None
    key=identity(settings,message_id)
    row=session.get(JobRun,key)
    if row is None:
        row=JobRun(run_id=key,job_name=source_name('telegram_voice'),status=stage,
            detail={'owner':settings.user_id,'message_id':message_id,'source_event_id':source_id})
        session.add(row)
    row.status=stage
    row.detail={**row.detail,'stage':stage,**({'failure_category':category} if category else {})}
    if stage in {'failed','processed'}:row.finished_at=utc_now()
    session.flush()
    return row


def followup(session,settings,message,text):
    quoted=message.get('reply_to_message') or {}
    if not quoted.get('voice') or (quoted.get('from') or {}).get('id')!=settings.telegram_allowed_user_id:
        return None
    if not re.fullmatch(r"(?:did you (?:check|hear|listen to|read|process|transcribe)(?: this| it| that| the voice(?: note| message)?)?(?: now| yet)?|have you (?:checked|heard|read|processed|transcribed)(?: this| it| that)?(?: now| yet)?|what did i say|what happened to (?:this|the voice note))[?!. ]*",text.strip(),re.I):
        return None
    from .permissions import policy
    if not policy(session,settings).read_records:return 'Reading stored voice status is disabled in your assistant permissions.'
    row=session.get(JobRun,identity(settings,quoted.get('message_id')))
    if not row or row.detail.get('owner')!=settings.user_id:
        return 'I do not have a verified transcript or processing receipt for that voice note. I cannot claim I checked it. Please resend it or send the text; I will report whether transcription succeeds.'
    if row.status=='failed':
        reason='timed out' if row.detail.get('failure_category')=='transcription_timeout' else 'failed'
        return f'Transcription of that voice note {reason}. I have not read or logged its contents. Please resend it or send text. I did not run a web search on its behalf.'
    if row.status in {'queued','downloading','transcribing'}:
        return 'That voice note is received and still awaiting transcription. I have not read or logged its contents yet.'
    if text.strip().lower().startswith('what did i say'):
        from .routine import routine_preferences
        if not routine_preferences(session,settings)['private_telegram_recall']:
            return 'The transcript is private; private Telegram recall is disabled in your settings.'
        from sqlalchemy import select
        from ..models import Conversation
        from .conversation_history import decrypt_history
        transcript=session.scalar(select(Conversation).where(Conversation.user_id==settings.user_id,
            Conversation.source_event_id==row.detail['source_event_id'],Conversation.role=='transcript',Conversation.privacy_class!='local_only'))
        if transcript and transcript.ciphertext:
            value=decrypt_history(transcript.ciphertext,settings).decode()
            return 'From your voice transcript (not a save receipt):\n'+value[:2400]+('…\nThe full transcript is retained encrypted.' if len(value)>2400 else '')
    return ('That voice note was transcribed. Its contents were processed; refer to the action receipt for what was actually saved.'
        if row.status=='processed' else 'The transcript is available, but I do not have a completed processing receipt yet. Nothing further is being claimed saved.')
