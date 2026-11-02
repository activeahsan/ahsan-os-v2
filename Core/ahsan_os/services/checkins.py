"""Owner routines, quiet hours, and durable check-in/commitment deliveries."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from ..models import Commitment, DailyPulse, Event, JobRun, Profile, ProjectionOutbox
from ..operational_time import active_timezone, ensure_aware, policy_date_for
from .event_store import queue_projection
from .routine import routine_preferences, is_quiet
from .conversation_history import owned_conversations
from .conversation_history import history_key, encrypt_history, history_key_id
from ..crypto import encrypt_secret
import base64
from conversation_state import state_from_messages


def _enqueue(session, settings, key, prompt, **metadata):
    if session.scalar(select(ProjectionOutbox).where(ProjectionOutbox.dedupe_key == key)):
        return 0
    run=session.get(JobRun,metadata['occurrence_id']) if metadata.get('occurrence_id') else None
    if run:
        run.status='queued';run.detail={**run.detail,'decision':'queued'}
    else:run = JobRun(job_name=key, status='queued', detail={'owner':settings.user_id, **metadata})
    session.add(run)
    session.flush()
    queue_projection(session,event_id=None,user_id=settings.user_id,target='telegram',job_type='adaptive_checkin',
        payload={'chat_id':settings.telegram_allowed_user_id,
                 'reply_ciphertext':base64.b64encode(encrypt_history(prompt.encode(),settings)).decode(),
                 'reply_key_version':history_key_id(settings),'checkin_run_id':run.run_id,
                 'routine_notification':True,
                 'expires_at':(datetime.now(timezone.utc)+timedelta(hours=24)).isoformat(),
                 **metadata},dedupe_key=key)
    return 1


def schedule_due_checkins(session, settings, now_utc=None):
    now = ensure_aware(now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    from .accountability import active,cutover,schedule
    # Disabling after cutover must not restart legacy initial prompts.
    accountability_active=cutover(settings,now)
    accountability_queued=schedule(session,settings,now) if active(settings,now) else 0
    profile = session.get(Profile,settings.user_id)
    if profile is None:
        profile = Profile(user_id=settings.user_id,operational_timezone=settings.operational_timezone)
        session.add(profile)
        session.flush()
    preferences = routine_preferences(session,settings)
    tz = active_timezone(profile.operational_timezone,profile.travel_timezone,profile.travel_until,now)
    local = now.astimezone(ZoneInfo(tz))
    from .conversation_history import decrypt_history
    from .permissions import policy
    permissions=policy(session,settings)
    recent = [r for r in owned_conversations(session,settings.user_id,40)
              if r.role=='user' and r.privacy_class!='local_only' and ensure_aware(r.created_at)>=now-timedelta(hours=24)] if permissions.read_records else []
    messages=[]
    for row in recent:
        try:
            content=(decrypt_history(row.ciphertext,settings).decode() if row.ciphertext and preferences['private_telegram_recall'] else row.content if row.privacy_class=='non_sensitive' else '')
            if content:messages.append({'timestamp':row.created_at,'content':content})
        except (ValueError,UnicodeError):continue
    sleep_state = state_from_messages(messages,now)
    sleep_until = (profile.profile_data or {}).get('sleep_until')
    reason=('permission_disabled' if not permissions.routine_outreach else
        'paused' if profile.checkins_paused_until and ensure_aware(profile.checkins_paused_until)>now else
        'quiet_hours' if is_quiet(local,preferences) else
        'sleeping' if sleep_state.status=='going_to_sleep' or (sleep_until and ensure_aware(datetime.fromisoformat(sleep_until))>now) else
        'active_conversation' if recent and max(ensure_aware(r.created_at) for r in recent)>now-timedelta(minutes=10) else None)
    day = policy_date_for(now,tz,settings)
    rest_day=(profile.profile_data or {}).get('rest_day_operational_date')==day.isoformat()
    from .pulse_state import effective_pulse
    pulse = effective_pulse(session, settings.user_id, day)
    from .scheduler_state import occurrence,decide
    for missed in session.scalars(select(JobRun).where(JobRun.job_name=='scheduled_occurrence',
        JobRun.detail['owner'].as_string()==settings.user_id,JobRun.status.in_(['scheduled','deferred']))):
        if ensure_aware(datetime.fromisoformat(missed.detail['expires_at']))<=now:
            decide(missed,now)
    from .event_store import canonical_hash
    schedule_version=canonical_hash(preferences)[:12]
    occurrences={}
    for offset in (0,1):
        for name in (() if accountability_active else ('morning','evening')):
            hour,minute=map(int,preferences[name].split(':'))
            due=(local+timedelta(days=offset)).replace(hour=hour,minute=minute,second=0,microsecond=0).astimezone(timezone.utc)
            key=f'checkin:{settings.user_id}:{name}:{due.astimezone(ZoneInfo(tz)).date()}:{tz}:{schedule_version}'
            row=occurrence(session,settings,key,due,kind=name,timezone_name=tz)
            if offset==0:occurrences[name]=(row,key)
    if reason:
        for row,key in occurrences.values():decide(row,now,reason)
        return accountability_queued
    commitments = list(session.scalars(select(Commitment).join(Event,Event.event_id==Commitment.event_id).where(
        Event.user_id==settings.user_id,Commitment.archived_at.is_(None),Commitment.status.in_(['proposed','confirmed','in_progress']),
        Commitment.pillar.in_(preferences['active_pillars']+['personal'])).order_by(Commitment.created_at).limit(100)))
    snoozes=(profile.profile_data or {}).get('commitment_snoozes',{})
    commitments=[c for c in commitments if not snoozes.get(c.commitment_id) or datetime.fromisoformat(snoozes[c.commitment_id])<=now]
    queued = accountability_queued
    # Saving the approved routine enables this one-time proposal cleanup.
    if (profile.profile_data or {}).get('routine') and not rest_day:
        state=(profile.profile_data or {}).get('commitment_cleanup')
        if state is None:
            state={'ids':[c.commitment_id for c in commitments if c.status=='proposed'],
                   'reviewed':[],'sent_round':[],'round':0}
        reviewed=set(state['reviewed'])
        live={c.commitment_id:c for c in commitments}
        reviewed.update(identity for identity in state['ids'] if identity not in live or live[identity].status!='proposed')
        if not set(state['sent_round'])-reviewed:
            selected=[identity for identity in state['ids'] if identity not in reviewed][:3]
            if selected:
                round_number=state['round']+1
                prompt='Let’s clear the older proposals, three at a time. None has been marked done.\n'
                prompt+='\n'.join('• '+live[identity].title[:160] for identity in selected)
                prompt+='\nFor each item, reply with its title and Done, Schedule, Later or Cancel. For Done, include the actual completion date if it was earlier.'
                queued+=_enqueue(session,settings,f'commitment-cleanup:{settings.user_id}:{round_number}',prompt,
                    review_commitment_ids=selected,cleanup_round=round_number)
                state={**state,'sent_round':selected,'round':round_number}
        profile.profile_data={**profile.profile_data,'commitment_cleanup':{**state,'reviewed':sorted(reviewed)}}
    for name in (() if accountability_active else ('morning','evening')):
        missing = [rating for rating in ('mood','energy','stress') if pulse is None or getattr(pulse,rating) is None]
        hour,minute = map(int,preferences[name].split(':'))
        due = local.replace(hour=hour,minute=minute,second=0,microsecond=0)
        decision,key=occurrences[name]
        prior=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
            ProjectionOutbox.target=='telegram',ProjectionOutbox.status.in_(['pending','processing','completed','delivery_unknown'])))
        already_sent=any(j.payload.get('checkin_kind')==name and j.payload.get('pulse_date')==day.isoformat()
            and j.payload.get('occurrence_id')!=decision.run_id for j in prior)
        if already_sent:
            decide(decision,now,'already_scheduled_under_previous_version');continue
        suppress='rest_day' if name=='morning' and rest_day else 'ratings_already_answered' if name=='evening' and rest_day and pulse and all(getattr(pulse,k) is not None for k in ('mood','energy','stress')) else None
        if not decide(decision,now,suppress):
            continue
        if name=='morning':
            if rest_day:continue
            agenda = [c for c in commitments if c.status=='confirmed' and c.scheduled_start_utc and
                      ensure_aware(c.scheduled_start_utc).astimezone(ZoneInfo(tz)).date()==local.date()]
            prompt = 'Morning check-in. What is your one priority today?'
            if agenda:
                prompt += '\nScheduled: '+'; '.join(c.title[:100] for c in agenda[:3])+'.'
            if sleep_state.status=='no_sleep':
                prompt += " You mentioned you hadn't slept; keep today's plan realistic."
            if missing:
                prompt += ' If useful, reply with '+', '.join(missing)+' from 0–10.'
        else:
            if rest_day and not missing:continue
            prompt = 'Rest day already noted. No activity or commitment update is needed.' if rest_day else 'Evening check-in. What got done today, or was it a rest day?'
            if missing:
                prompt += ' If useful, reply with '+', '.join(missing)+' from 0–10.'
            overdue = [c for c in commitments if not c.scheduled_start_utc or ensure_aware(c.scheduled_end_utc or c.scheduled_start_utc)<now]
            if overdue and not rest_day:
                prompt += '\nOpen items: '+'; '.join(c.title[:100] for c in overdue[:3])+'. Reply Done, Schedule, Later or Cancel for an item.'
        queued += _enqueue(session,settings,key,prompt,
                           occurrence_id=decision.run_id,
                           timezone=tz,checkin_kind=name,
                           pulse_fields=missing,
                           pulse_date=day.isoformat(),
                           rest_day_optional=rest_day,
                           expires_at=decision.detail['expires_at'],
                           review_commitment_ids=[c.commitment_id for c in overdue[:3]] if name=='evening' and not rest_day else [])
    for c in commitments:
        if c.status!='confirmed' or not c.scheduled_start_utc or not c.scheduled_end_utc:
            continue
        for phase,due in [('before',ensure_aware(c.scheduled_start_utc)-timedelta(minutes=15)),
                          ('after',ensure_aware(c.scheduled_end_utc)+timedelta(minutes=15))]:
            # A due time inside quiet hours must remain deliverable at wake-up,
            # rather than vanish because the original one-hour window elapsed.
            effective_due=due
            due_local=due.astimezone(ZoneInfo(tz))
            if is_quiet(due_local,preferences):
                hour,minute=map(int,preferences['quiet_end'].split(':'))
                wake=due_local.replace(hour=hour,minute=minute,second=0,microsecond=0)
                if wake<=due_local:wake+=timedelta(days=1)
                effective_due=wake.astimezone(timezone.utc)
            if phase=='before' and now>=ensure_aware(c.scheduled_start_utc):
                continue  # Never call an already-started activity "coming up".
            if not effective_due<=now<effective_due+timedelta(hours=1) or now>=due+timedelta(hours=24):
                continue
            prompt = ('Coming up: ' if phase=='before' else 'How did this go: ')+c.title[:200]
            if phase=='after':
                prompt += '? Reply Done, Reschedule or Skip. Your response will be linked to this item.'
            queued += _enqueue(session,settings,f'commitment-reminder:{settings.user_id}:{c.commitment_id}:{c.revision}:{phase}',
                prompt,commitment_id=c.commitment_id,commitment_revision=c.revision,phase=phase,
                expires_at=(ensure_aware(c.scheduled_start_utc) if phase=='before' else now+timedelta(hours=24)).isoformat())
    session.flush()
    return queued
