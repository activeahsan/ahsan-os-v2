"""Natural note requests resolve exact source text and prepare guarded previews."""
import hashlib,re
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import CoachAction,ProjectionOutbox
from .conversation_history import store_private_turn
from .telegram_delivery import queue_private_reply
from .telegram_references import resolve


def save_requested(text):
    value=text.strip()
    return bool(re.match(r'^(?:(?:please|can you|could you|would you|i want you to|i want to|i need you to)\s+)*(?:save|put|add|write|keep)\b',value,re.I)
        and re.search(r'\bobsidian\b',value,re.I)) or bool(re.match(r'^i want (?:this|it|that|the note|my check.in) saved (?:in|to) obsidian[.! ]*$',value,re.I))


def status_requested(text):
    return bool(re.match(r'^(?:did|have|has|was|is|can you check|check whether)\b',text.strip(),re.I)
        and re.search(r'\b(?:save|saved|written|synced)\b',text,re.I) and re.search(r'\bobsidian\b',text,re.I))


def _latest_journal(session,settings):
    row=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_journal').order_by(CoachAction.created_at.desc()).limit(1))
    if not row:return None
    from ..operational_time import ensure_aware
    if datetime.now(timezone.utc)-ensure_aware(row.created_at)>timedelta(days=3):return None
    if not row.proposal.get('message_id'):return None
    return resolve(session,settings,{'message_id':row.proposal['message_id'],'from':{'id':settings.telegram_allowed_user_id}})


async def handle(session,settings,message,text,source_id,occurred,profile,envelope,*,semantic_save=False,prefix=''):
    # A semantic proposal may prepare a preview, never authorize the write.
    save=semantic_save or save_requested(text);status=status_requested(text)
    correction=bool(re.fullmatch(r"(?:no[, ]*)?(?:not (?:an? )?activity|it(?:'s| is) (?:a )?note)[.! ]*",text.strip(),re.I))
    if not (save or status or correction):return None
    from .permissions import require
    from .owner_lock import lock_owner
    lock_owner(session,settings.user_id)
    def answer(reply,**result):
        if prefix:reply=prefix+'\n\n'+reply
        store_private_turn(session,settings,source_id,'user',text,occurred_at=occurred)
        store_private_turn(session,settings,source_id,'assistant',reply)
        delivery=queue_private_reply(session,settings,source_id,reply)
        action_id=result.get('action_id')
        if action_id:
            action=session.get(CoachAction,action_id)
            if action:action.proposal={**action.proposal,'preview_delivery_job_id':delivery.job_id}
        session.delete(envelope);session.commit()
        return {'ok':True,'note_request':True,'delivery_job_id':delivery.job_id,**result}
    try:
        require(session,settings,'read_records')
        original=resolve(session,settings,message.get('reply_to_message')) if message.get('reply_to_message') else None
        from vault_actions import requested_save
        clean=re.sub(r'^(?:(?:please|can you|could you|would you|i want you to|i want to|i need you to)\s+)+','',text.strip(),flags=re.I)
        inline=requested_save(clean) if save else None
        if re.fullmatch(r'(?:save|put|add|write|keep)\s+(?:it|this|that)(?:\s+(?:note|journal|check.in))?\s+(?:in|to|into)\s+obsidian[.!? ]*',clean,re.I):inline=None
        if inline and re.fullmatch(r'(?:it|this|that|this note|that note|my check.in)',inline,re.I):inline=None
        if message.get('reply_to_message') and not original and not inline:
            return answer('I could not verify the original owner message behind that reply. Please send the note text directly; nothing has been saved.')
        if correction and not original:
            from .telegram import _pending_obsidian_action
            if _pending_obsidian_action(session,settings):
                return answer('Right—this is a note, not an activity. The Obsidian preview above is waiting for confirmation; no Calendar event or activity was created.')
            return answer('Understood—you mean a note, not a scheduled activity. Reply to the note you want saved in Obsidian so I can show the exact text first. No activity was created.')
        if not original and not inline and semantic_save:
            return answer('Which original message should I save in Obsidian? Reply to it so I can show its exact text; nothing has been saved.',clarification_required=True)
        if not original and not inline:original=_latest_journal(session,settings)
        if not original and not inline:
            return answer('Which note should I use? Reply to the original message, or include its text. Nothing has been saved or scheduled.')
        body=inline or original['text']
        from ..privacy import deterministic_privacy
        if deterministic_privacy(body).value=='local_only':
            return answer('That note is restricted to local-only storage. I will not copy it to the cloud vault. No note or activity was created.')
        checksum=hashlib.sha256(body.encode()).hexdigest()
        source=original['source_id'] if original and not inline else source_id
        actions=list(session.scalars(select(CoachAction).where(CoachAction.user_id==settings.user_id,
            CoachAction.action_type=='obsidian_write').order_by(CoachAction.created_at.desc()).limit(100)))
        matches=[a for a in actions if a.proposal.get('quoted_source_event_id')==source or
            (not a.proposal.get('quoted_source_event_id') and a.proposal.get('checksum')==checksum)]
        completed=next((a for a in matches if a.status=='completed'),None)
        if completed:
            return answer('This exact note has a completed online Obsidian save receipt. That does not prove your phone has downloaded it; Obsidian downloads it on its next successful connector sync.',saved_online=True)
        from ..operational_time import ensure_aware
        for a in matches:
            if a.status=='proposed' and datetime.now(timezone.utc)-ensure_aware(a.created_at)>timedelta(minutes=30):a.status='expired'
        pending=next((a for a in matches if a.status in {'proposed','confirmed'}),None)
        if status:
            if pending:
                job=session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
                    ProjectionOutbox.target=='obsidian',ProjectionOutbox.payload['action_id'].as_string()==pending.action_id).order_by(ProjectionOutbox.created_at.desc()).limit(1))
                if job and job.status in {'blocked','failed'}:
                    return answer('The Obsidian save is blocked or failed, not completed. The original text is retained; I have not queued another copy or claimed it is on your phone.')
                return answer('The exact Obsidian preview is waiting for your confirmation; it is not saved yet.' if pending.status=='proposed' else
                    'This exact note is queued for Obsidian. I do not have a completed online-save receipt yet.')
            return answer('I do not have a completed Obsidian save receipt for this exact message. Retaining a check-in or a conversation is not an Obsidian save. I can prepare the original text for saving if you ask.')
        require(session,settings,'note_changes')
        from .telegram_actions import pending_action as pending_change,action_data
        other=pending_change(session,settings)
        if other and action_data(other,settings):
            return answer('Another change preview is waiting. Confirm or cancel that exact preview before creating the Obsidian preview. Your source message is retained; no note was saved or activity created.')
        from .telegram import _pending_obsidian_action,_create_obsidian_write_proposal
        waiting=_pending_obsidian_action(session,settings)
        if waiting and (not pending or waiting.action_id!=pending.action_id):
            return answer('A different Obsidian preview is waiting. Confirm or cancel that one before preparing another note. Nothing new was saved.')
        if pending and pending.status=='confirmed':
            return answer('This exact note is already queued for online saving; I have not queued another copy.')
        stamp=datetime.fromisoformat(original['occurred_at']) if original and not inline else occurred
        action=pending
        if not action:
            action,_=_create_obsidian_write_proposal(session,settings,source_event_id=source_id,text=body,occurred_at=stamp,profile=profile)
            action.proposal={**action.proposal,'quoted_source_event_id':source,'content_fingerprint':checksum,
                'source_occurred_at':stamp.isoformat()}
        reply=('Obsidian note preview—not saved yet. No activity or Calendar event will be created.\n'
            'Destination: Telegram Saves\nOriginal message date: '+stamp.astimezone(ZoneInfo(settings.operational_timezone)).strftime('%B %d, %Y')+
            '\nExact original text:\n'+body+'\n\nConfirm this exact note within 30 minutes, or cancel. Online saving and phone download are separate.')
        return answer(reply,requires_confirmation=True,action_id=action.action_id)
    except ValueError:
        return answer('I could not prepare or read that note with the current permissions or source information. Nothing was saved or scheduled.')


def identity_reply(session,settings,text):
    if len(text)>240:return None
    if not (re.search(r'\bintroduce yourself\b',text,re.I) or
        re.search(r'\bhow (?:do you|does (?:this|the bot)) (?:work|operate)\b|\b(?:your|the) mechanism\b',text,re.I)):
        return None
    from .permissions import policy
    p=policy(session,settings)
    return ("I'm Ahsan OS, your AI workspace assistant. I read your message and relevant conversation context, then use permitted tools when I need to check records. "
        'I can retain check-ins and books you mention, check commitments, and help with notes and scheduling. '
        +('Clear ratings and unambiguous completions can be logged directly, with a receipt. ' if p.explicit_logging else 'Logging is currently disabled. ')
        +'Note edits and Calendar changes need an exact preview and your confirmation. A queued save is not a completed save. '
        'The cloud worker runs scheduled check-ins and sync jobs even with your PC off; I am not continuously watching you. '
        +('Proactive anomaly questions are enabled under your current controls. ' if settings.proactive_anomalies_enabled and p.anomaly_questions else 'Proactive anomaly questions are currently off while the shadow review runs. ')
        +'Your permissions control what I can read or change. What would you like to do?')
