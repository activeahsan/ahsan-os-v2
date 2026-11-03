from __future__ import annotations

import asyncio
import base64
import json
import hashlib
import re
from datetime import date, datetime, timedelta, timezone
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crypto import read_key, seal
from ..models import CoachAction, ConnectionStatus, Conversation, EncryptedEnvelope, Event, Profile, ProjectionOutbox, TelegramRecallAudit
from ..operational_time import active_timezone, ensure_aware
from ..privacy import deterministic_privacy, combine_privacy
from ..schemas import AssistantQuery, ContextObservationIn, DailyPulseIn, EventCreate, PrivacyClass
from ..settings import Settings
from .envelope_delivery import seal_for_delivery
from .ai import AIInterpreter
from .connections import record_connection
from .behavioral import record_context_observation, record_daily_pulse
from .event_store import apply_interpretation, create_event, find_event, queue_projection
from .retention import calculate_envelope_expiry
from .coach import assistant_context, smart_coach_reply
from .private_memory import (
    PrivateMemoryUnavailable,
    private_memory_available,
    record_recall_audit,
    upsert_private_document,
)
from conversation_state import immediate_sleep_reply, state_from_messages
from .routine import routine_preferences
from .conversation_history import owned_conversations, history_messages, store_private_turn
from .telegram_delivery import queue_private_reply
from vault_actions import requested_save
from .conversation_contract import bounded_turn
from .message_channel import channel,source_name,message_identity


def telegram_token(settings: Settings) -> str:
    if settings.environment in {"production"}:
        return settings.telegram_bot_token
    return settings.telegram_staging_bot_token


async def telegram_api(settings: Settings, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    token = telegram_token(settings)
    if not token:
        raise RuntimeError("staging Telegram bot token is not configured")
    async with httpx.AsyncClient(timeout=20.0) as client:
        response = await client.post(f"https://api.telegram.org/bot{token}/{method}", json=payload)
        response.raise_for_status()
        result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Telegram API rejected the request")
    return result["result"]


class TelegramDeliveryUnknown(RuntimeError):
    def __init__(self, receipts=None):
        super().__init__('Telegram delivery requires reconciliation')
        self.receipts = receipts or []


async def send_message(settings: Settings, chat_id: int | str, text: str, reply_markup=None) -> list[int | None]:
    if settings.notification_channel=='disabled':raise ValueError('Notifications disabled')
    if settings.notification_channel=='discord':
        from .discord_channel import send_message as discord_send
        return await discord_send(settings,chat_id,text,reply_markup)
    # Telegram limits messages by UTF-16 units. Prefer paragraph boundaries and
    # return content-free receipts; never silently truncate a report or answer.
    remaining = text
    receipts = []
    while remaining:
        size = 0
        end = 0
        for end,char in enumerate(remaining,1):
            size += 2 if ord(char)>0xFFFF else 1
            if size>3900:
                end -= 1
                break
        if end<len(remaining):
            boundary = remaining.rfind('\n\n',0,end)
            if boundary>500:
                end=boundary
        chunk,remaining=remaining[:end],remaining[end:].lstrip('\n')
        try:
            result=await telegram_api(settings,'sendMessage',{'chat_id':chat_id,'text':chunk,**({'reply_markup':reply_markup} if reply_markup and not remaining else {})})
        except httpx.TransportError as exc:
            raise TelegramDeliveryUnknown(receipts) from None
        except Exception:
            if receipts:
                raise TelegramDeliveryUnknown(receipts) from None
            raise
        identity=result.get('message_id') if isinstance(result,dict) else None
        if type(identity) is not int or identity<=0:raise TelegramDeliveryUnknown(receipts)
        receipts.append(identity)
    if settings.environment!='test':
        from ..database import SessionLocal
        with SessionLocal() as delivery_session:
            record_connection(delivery_session,'telegram',status='connected',success=True)
            delivery_session.commit()
    return receipts


async def download_voice(settings: Settings, file_id: str) -> bytes:
    if channel()=='discord':
        from .discord_channel import download_voice as discord_voice
        return await discord_voice(settings,file_id)
    file_info = await telegram_api(settings, "getFile", {"file_id": file_id})
    file_path = file_info.get("file_path")
    if not file_path:
        raise RuntimeError("Telegram did not return a voice file path")
    token = telegram_token(settings)
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(f"https://api.telegram.org/file/bot{token}/{file_path}")
        response.raise_for_status()
        if len(response.content) > 20_000_000:
            raise RuntimeError("voice note exceeds the supported size")
        return response.content


def _message_from_update(update: dict[str, Any]) -> dict[str, Any] | None:
    return update.get("message") or update.get("edited_message")


def _profile_timezone(session: Session, settings: Settings, now: datetime) -> tuple[Profile, str]:
    profile = session.get(Profile, settings.user_id)
    if profile is None:
        profile = Profile(user_id=settings.user_id, operational_timezone=settings.operational_timezone)
        session.add(profile)
        session.flush()
    timezone_name = active_timezone(
        profile.operational_timezone,
        profile.travel_timezone,
        profile.travel_until,
        now,
    )
    return profile, timezone_name


def _pulse_from_text(text: str, source_event_id: str, occurred_at: datetime, timezone_name: str) -> DailyPulseIn | None:
    from .telegram_checkins import rating_values
    values,_=rating_values(text)
    if not values:
        return None
    tag = None
    lowered = text.lower()
    tags = {
        "bereavement_context": ("bereavement", "grief", "passed away", "died"),
        "illness_self_reported": ("ill", "sick", "fever", "unwell"),
        "interpersonal_stress": ("argument", "conflict", "fight"),
        "financial_stress": ("financial stress", "money stress"),
        "work_conflict": ("manager conflict", "work conflict"),
        "acute_schedule_disruption": ("power outage", "schedule changed", "unexpected shift"),
    }
    for candidate, phrases in tags.items():
        if any(phrase in lowered for phrase in phrases):
            tag = candidate
            break
    return DailyPulseIn(
        source_event_id=f"{source_event_id}:pulse",
        occurred_at=occurred_at,
        source_timezone=timezone_name,
        mood=values.get("mood"),
        energy=values.get("energy"),
        stress=values.get("stress"),
        context_tag=tag,
        timing="momentary",
    )


_RECALL_PREFIXES = (
    "what did ", "what have ", "show me ", "tell me ", "recall ", "how many ",
    "why were ", "why was ", "why did ", "did my ", "what is my ", "what's my ",
    "compare ", "summarize ", "give me my ", "list my ", "how am i ",
)
_PRIVATE_HINTS = (
    "what did i write", "what did i say", "my journal", "my notes", "obsidian",
    "private", "intimate", "personal note", "in my diary", "remember when i",
)


def _help_reply(command: str) -> str | None:
    lowered = command.strip().lower()
    if lowered == "/help recall":
        return (
            "Recall commands:\n"
            "• Ask normally for dashboard-safe data, e.g. ‘What did I do last week?’\n"
            "• For indexed Obsidian or sensitive Telegram context, use `private recall <question>`.\n"
            "• Private recall applies to that request only and shows its sync time."
        )
    if lowered == "/help privacy":
        return (
            "Privacy commands:\n"
            "• Dashboard-safe questions never search private notes.\n"
            "• `private recall <question>` explicitly authorizes one bounded private search.\n"
            "• Private index content is encrypted at rest; ordinary logs store hashes and metadata only."
        )
    if lowered in {"/help", "/start"}:
        return "I can log, recall dashboard data, schedule, and help with privacy. Try `/help recall` or `/help privacy`."
    return None


def _private_recall_request(text: str) -> tuple[bool, str]:
    lowered = text.strip().lower()
    if lowered == "private recall":
        return True, ""
    prefix = "private recall "
    if lowered.startswith(prefix):
        return True, text.strip()[len(prefix):].strip()
    return False, text.strip()


def _looks_private(text: str) -> bool:
    lowered = text.lower()
    has_hint = any(hint in lowered for hint in _PRIVATE_HINTS)
    # A private word in a normal log ("I wrote a private note") is not a
    # recall request.  Only suggest the explicit mode when the user is asking
    # to retrieve context.
    retrieval = lowered.endswith("?") or any(
        phrase in lowered
        for phrase in ("what did", "what have", "show me", "tell me", "recall", "remember", "find", "search")
    )
    return has_hint and retrieval


def _looks_like_recall(text: str) -> bool:
    lowered = text.strip().lower()
    if lowered.startswith(("schedule ", "save ", "correct ", "log ", "record ", "i completed ", "i did ")):
        return False
    if re.match(r"^(?:i (?:completed|finished|did|studied|walked|ran|slept)|completed |finished )",lowered):
        return False
    if lowered.endswith("?") or lowered.startswith(_RECALL_PREFIXES):
        return True
    return bool(re.match(r'^(?:how|why|what|when|where|which|can you|could you|find|search|compare|summarize|give me|list my|remember what)\b',lowered))


def _seal_update(
    session: Session,
    settings: Settings,
    source_event_id: str,
    plaintext: bytes,
    profile: Profile,
) -> EncryptedEnvelope:
    existing = session.scalar(
        select(EncryptedEnvelope).where(
            EncryptedEnvelope.source == source_name('telegram'),
            EncryptedEnvelope.source_event_id == source_event_id,
        )
    )
    ciphertext, checksum, recipient = seal_for_delivery(plaintext, settings)
    now = datetime.now(timezone.utc)
    expires = calculate_envelope_expiry(
        now,
        settings.envelope_retention_days,
        profile.vacation_until,
        settings.envelope_vacation_max_days,
    )
    if existing:
        existing.ciphertext = ciphertext
        existing.checksum = checksum
        existing.expires_at = expires
        existing.status = "received"
        existing.recipient_type = recipient['recipient_type']
        existing.key_id = recipient['key_id']
        return existing
    envelope = EncryptedEnvelope(
        **recipient,
        user_id=settings.user_id,
        source=source_name('telegram'),
        source_event_id=source_event_id,
        ciphertext=ciphertext,
        checksum=checksum,
        expires_at=expires,
    )
    session.add(envelope)
    session.flush()
    return envelope


def _pending_obsidian_action(session: Session, settings: Settings) -> CoachAction | None:
    action=session.scalar(
        select(CoachAction)
        .where(CoachAction.user_id == settings.user_id, CoachAction.action_type == "obsidian_write", CoachAction.status == "proposed")
        .order_by(CoachAction.created_at.desc())
        .limit(1)
    )
    if action and datetime.now(timezone.utc)-ensure_aware(action.created_at)>timedelta(minutes=30):
        action.status='expired'
        return None
    return action


def _create_obsidian_write_proposal(
    session: Session,
    settings: Settings,
    *,
    source_event_id: str,
    text: str,
    occurred_at: datetime,
    profile: Profile,
) -> tuple[CoachAction, EncryptedEnvelope]:
    if not text.strip() or len(text) > 20_000:
        raise ValueError("Obsidian text must be between 1 and 20,000 characters")
    from .permissions import require,policy_fingerprint
    require(session,settings,'note_changes')
    action_id = hashlib.sha256(f"{settings.user_id}:{source_event_id}".encode()).hexdigest()[:32]
    checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
    privacy = deterministic_privacy(text).value
    if privacy=='local_only':raise ValueError('Restricted text cannot be written to cloud notes')
    worker = session.get(ConnectionStatus, "cloud_worker" if settings.cloud_vault_materialization_enabled else "windows_worker")
    worker_online = bool(worker and worker.status in {"healthy", "connected"})
    action = CoachAction(
        action_id=action_id,
        user_id=settings.user_id,
        action_type="obsidian_write",
        proposal={
            "target_note": "07 Insights/Insight Inbox/Telegram Saves.md",
            "target_section": f"telegram-write-{action_id}",
            "checksum": checksum,
            "privacy_class": privacy,
            "source_event_id": source_event_id,
            "worker_online": worker_online,
            "policy_fingerprint":policy_fingerprint(session,settings),
        },
        status="proposed",
        idempotency_key=f"telegram-obsidian:{source_event_id}",
    )
    raw = json.dumps(
        {
            "obsidian_write": {
                "action_id": action_id,
                "text": text,
                "occurred_at": occurred_at.isoformat(),
            }
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    ciphertext, checksum, recipient = seal_for_delivery(raw, settings,privacy_class=privacy)
    envelope = EncryptedEnvelope(
        **recipient,
        user_id=settings.user_id,
        source=source_name('telegram_obsidian_write'),
        source_event_id=source_event_id,
        ciphertext=ciphertext,
        checksum=checksum,
        content_type="application/obsidian-write+json",
        privacy_class=privacy,
        status="awaiting_windows",
        expires_at=calculate_envelope_expiry(
            datetime.now(timezone.utc),
            settings.envelope_retention_days,
            profile.vacation_until,
            settings.envelope_vacation_max_days,
        ),
    )
    session.add(action)
    session.add(envelope)
    session.flush()
    return action, envelope


async def _process_telegram_update(
    session: Session,
    settings: Settings,
    raw_body: bytes,
) -> dict[str, Any]:
    try:
        update = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid update") from exc
    update_id = update.get("update_id")
    if update.get('callback_query'):
        from .accountability import callback
        try:result=callback(session,settings,update)
        except ValueError:
            session.rollback();return {'ok':True,'callback_unavailable':True}
        session.commit();return {'ok':True,'notification_control':result}
    message = _message_from_update(update)
    if update_id is None or message is None:
        return {"ok": True, "ignored": True}

    sender_id = (message.get("from") or {}).get("id")
    if settings.telegram_allowed_user_id is None or sender_id != settings.telegram_allowed_user_id:
        return {"ok": True, "ignored": True}

    source_event_id = message_identity(settings,update_id)
    async def send_message(_settings, _chat, response):
        # All interactive responses use the encrypted delivery outbox, not inline HTTP.
        queue_private_reply(session,settings,source_event_id,response)
        session.commit()
        return []
    existing_audit = session.scalar(
        select(TelegramRecallAudit).where(
            TelegramRecallAudit.user_id == settings.user_id,
            TelegramRecallAudit.source_event_id == source_event_id,
        )
    )
    if existing_audit:
        return {"ok": True, "duplicate": True, "recall_audit_id": existing_audit.audit_id}
    existing_event = find_event(session, "telegram", source_event_id,settings.user_id)
    if existing_event:
        return {"ok": True, "duplicate": True, "event_id": existing_event.event_id}
    previous_preview=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key==source_event_id,CoachAction.action_type=='telegram_change'))
    if previous_preview and previous_preview.proposal.get('preview_delivery_job_id'):
        return {'ok':True,'duplicate':True,'action_id':previous_preview.action_id}

    occurred_at = datetime.fromtimestamp(message.get("date", int(datetime.now().timestamp())), tz=timezone.utc)
    profile, timezone_name = _profile_timezone(session, settings, occurred_at)
    # Help is intentionally available even while Windows encryption keys are
    # being rotated or the worker is offline.  It does not ingest or persist
    # the message at all.
    early_help = _help_reply(message.get("text") or message.get("caption") or "")
    if early_help:
        await send_message(settings, sender_id, early_help)
        return {"ok": True, "help": True}
    if (message.get('text') or '').strip().lower() == '/pair obsidian':
        from .cloud_vault import new_pairing, VaultError
        try:
            pair = new_pairing(session,settings.user_id,settings)
            session.commit()
            await send_message(settings,sender_id,'Obsidian pairing code (one use, valid for 10 minutes):\n' + pair['code'] + '\nPaste it in Ahsan OS Sync settings. Never share it.')
        except VaultError:
            await send_message(settings,sender_id,'Cloud vault pairing is not enabled yet. Your current Windows sync is unchanged.')
        return {'ok':True,'pairing':True}
    preferences = routine_preferences(session, settings)
    initial_text = message.get('text') or message.get('caption') or ''
    if deterministic_privacy(initial_text) == PrivacyClass.LOCAL_ONLY:
        from .restricted_intake import quarantine
        result = quarantine(session, settings, source_event_id, raw_body)
        session.commit()
        return result
    envelope = _seal_update(session, settings, source_event_id, raw_body, profile)
    session.commit()  # ciphertext is durable before any interpretation call

    text = message.get("text") or message.get("caption")
    source_kind = source_name('telegram_text')
    if not text and message.get("voice"):
        source_kind = source_name('telegram_voice_transcript')
        from .voice_status import update as voice_update
        cached=session.scalar(select(Conversation).where(Conversation.user_id==settings.user_id,
            Conversation.source_event_id==source_event_id,Conversation.role=='transcript'))
        if cached:
            from ..crypto import decrypt_secret
            from .conversation_history import history_key
            from .conversation_history import decrypt_history
            text=decrypt_history(cached.ciphertext,settings).decode()
        else:
            try:
                from openai import OpenAIError,APITimeoutError
                voice_update(session,settings,message,source_event_id,'downloading');session.commit()
                audio = await download_voice(settings, message["voice"]["file_id"])
                interpreter = AIInterpreter(settings)
                voice_update(session,settings,message,source_event_id,'transcribing');session.commit()
                text = await asyncio.to_thread(interpreter.transcribe_bytes, audio, session=session)
                if not text or not text.strip():raise ValueError('Empty transcript')
            except (OpenAIError,httpx.HTTPError,ValueError,RuntimeError) as error:
                timed_out=isinstance(error,(APITimeoutError,httpx.TimeoutException))
                category='transcription_timeout' if timed_out else 'voice_unavailable'
                voice_update(session,settings,message,source_event_id,'failed',category)
                queue_private_reply(session,settings,source_event_id,
                    ('Voice transcription timed out.' if timed_out else 'I could not transcribe this voice note.')+
                    ' I have not read or logged its contents. Your encrypted request is retained; please resend the note or send text. It will not be retried automatically.')
                envelope.status='voice_transcription_unavailable';session.commit()
                return {'ok':True,'voice_unavailable':True}
            if deterministic_privacy(text) != PrivacyClass.LOCAL_ONLY:
                store_private_turn(session,settings,source_event_id,'transcript',text)
            session.commit()
        voice_update(session,settings,message,source_event_id,'transcribed');session.commit()
        combined = json.dumps(
            {"telegram_update": update, "voice_transcript": text},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        envelope = _seal_update(session, settings, source_event_id, combined, profile)
        session.commit()
    if not text:
        envelope.status = "ignored"
        session.commit()
        return {"ok": True, "ignored": True}

    if deterministic_privacy(text) == PrivacyClass.LOCAL_ONLY:
        from .restricted_intake import quarantine
        result=quarantine(session,settings,source_event_id,
            json.dumps({'telegram_update':update,'voice_transcript':text}).encode(),
            external_processing=source_kind.endswith('_voice_transcript'))
        session.commit()
        return result

    # Help and recall are read-only conversational paths.  They deliberately
    # bypass event interpretation so a question can never become a fake log.
    help_reply = _help_reply(text)
    if help_reply:
        session.delete(envelope)
        session.commit()
        await send_message(settings, sender_id, help_reply)
        return {"ok": True, "help": True}

    pending_action = _pending_obsidian_action(session, settings)
    if message.get('forward_origin') or message.get('forward_from'):
        queue_private_reply(session,settings,source_event_id,'Forwarded content is evidence, not authorization. Tell me directly what you want to log or change; nothing has been changed.')
        session.delete(envelope);session.commit()
        return {'ok':True,'forwarded_read_only':True}
    from .telegram_references import remember
    remember(session,settings,message,source_event_id,text,occurred_at)
    from .telegram_notes import handle as handle_note,identity_reply
    if any(message.get(k) for k in ('forward_origin','forward_from','external_reply')):
        reply='I received the forwarded material, but it is not authorization to log or change your records. Tell me in your own message what you want me to do with it.'
        store_private_turn(session,settings,source_event_id,'user',text,occurred_at=occurred_at)
        store_private_turn(session,settings,source_event_id,'assistant',reply)
        queue_private_reply(session,settings,source_event_id,reply)
        session.delete(envelope);session.commit()
        return {'ok':True,'forwarded_read_only':True}
    identity=identity_reply(session,settings,text)
    if identity:
        store_private_turn(session,settings,source_event_id,'user',text,occurred_at=occurred_at)
        store_private_turn(session,settings,source_event_id,'assistant',identity)
        queue_private_reply(session,settings,source_event_id,identity)
        session.delete(envelope);session.commit()
        return {'ok':True,'identity_reply':True}
    note=await handle_note(session,settings,message,text,source_event_id,occurred_at,profile,envelope)
    if note:return note
    from .telegram_checkins import handle as handle_checkin
    checkin=await handle_checkin(session,settings,message,text,source_event_id,occurred_at,timezone_name,envelope)
    if checkin:return checkin
    if text.strip().lower() in {'confirm','confirm it','approve'} and not pending_action:
        from .telegram_actions import pending_action as pending_change
        if not pending_change(session,settings):
            queue_private_reply(session,settings,source_event_id,'There is no current preview to confirm. It may have expired or already completed; no additional change was made.')
            session.delete(envelope);session.commit()
            return {'ok':True,'no_pending_action':True}
    if text.strip().lower() in {'undo last log','undo my last log','undo the last log'} and not pending_action:
        from ..schemas import Interpretation
        return await _preview_natural_action(session,settings,source_event_id,text,sender_id,envelope,
            Interpretation(event_type='correction.requested',intent='action',requested_action='undo_last_log',
                safe_summary='Owner requested a reversible undo',assistant_reply='Preparing a reversible undo preview.',privacy_class='sensitive'))
    if not pending_action:
        from .assistant_actions import registration_request
        registration=registration_request(session,settings,text,source_event_id)
        if registration:
            queue_private_reply(session,settings,source_event_id,registration)
            session.delete(envelope);session.commit()
            return {'ok':True,'workspace_registration_preview':True}
        from .telegram_actions import handle_confirmation,handle_commitment_reply
        reply=handle_confirmation(session,settings,text,message,source_id=source_event_id)
        if reply is None:
            from .voice_status import followup as voice_followup
            reply=voice_followup(session,settings,message,text)
        if reply is None and settings.telegram_operation_state_enabled:
            from .commitment_dialogue import handle as handle_operation
            reply=handle_operation(session,settings,message,text,source_event_id,timezone_name)
            if reply is not None:
                from .telegram_facts import explicit_facts
                from .permissions import policy
                facts=explicit_facts(session,settings,message,text,source_event_id,occurred_at,timezone_name,
                    skip_completions=True) if policy(session,settings).explicit_logging else None
                if facts:reply+='\n'+facts
        if reply is None:
            from .telegram_actions import removal_request
            reply=removal_request(session,settings,message,text,source_event_id)
        if reply is None:
            from .telegram_facts import explicit_facts
            from .permissions import policy
            reply=explicit_facts(session,settings,message,text,source_event_id,occurred_at,timezone_name) if policy(session,settings).explicit_logging else None
            from .routine import explicit_rest_day
            simple_rest=bool(re.fullmatch(r"(?:today is (?:a )?|it(?:'s| is) (?:a )?|a )?rest day[.! ]*",text.strip(),re.I))
            if reply is not None and not simple_rest:
                # Inspect the complete turn before returning a facts receipt.
                # A pulse or completion must not swallow a second intention.
                from .turns import interpret_once
                from .telegram_actions import preview_action
                turn=await interpret_once(session,settings,source_event_id,text,
                    occurred_at=occurred_at,source_timezone=timezone_name)
                if settings.telegram_operation_state_enabled and turn.interpretation.actions:
                    from .commitment_dialogue import handle as handle_operation
                    operation=handle_operation(session,settings,message,text,source_event_id,timezone_name,
                        actions=turn.interpretation.actions)
                    if operation:reply+='\n'+operation
                if turn.interpretation.journal_entry and settings.telegram_semantic_journals_enabled:
                    from .telegram_checkins import handle as handle_journal
                    return await handle_journal(session,settings,message,text,source_event_id,occurred_at,
                        timezone_name,envelope,interpretation_result=turn)
                from .turn_accounting import completed_parts,retain_remainder,residual_question
                receipts=completed_parts(session,settings,source_event_id,text,turn.interpretation)
                if receipts:reply+='\n'+'\n'.join(receipts)
                question=residual_question(turn.interpretation,text)
                if turn.interpretation.unhandled_text and not question:
                    reply+='\n'+retain_remainder(session,settings,source_event_id,turn.interpretation.unhandled_text)
                if turn.interpretation.requested_action=='obsidian_save' and settings.telegram_semantic_notes_enabled:
                    return await _semantic_note_preview(session,settings,source_event_id,text,envelope,prefix=reply)
                if turn.interpretation.commitments and turn.interpretation.privacy_class != PrivacyClass.LOCAL_ONLY:
                    action,preview=preview_action(session,settings,source_event_id,turn.interpretation,owner_text=text,message=message)
                    reply+='\n\n'+preview
                elif turn.interpretation.intent=='action':
                    reply+='\nAny additional change is not saved yet. Please tell me the target so I can prepare an exact preview.'
                if question:
                    return await _answer_recall(session,settings,source_event_id,question,sender_id,envelope,
                        preferences['private_telegram_recall'],prefix=reply,original_text=text)
        if reply is None:
            reply=handle_commitment_reply(session,settings,message,text,source_event_id,timezone_name)
        if reply is not None:
            store_private_turn(session,settings,source_event_id,'user',text)
            store_private_turn(session,settings,source_event_id,'assistant',reply)
            delivery=queue_private_reply(session,settings,source_event_id,reply)
            if settings.telegram_operation_state_enabled:
                from .commitment_dialogue import bind_delivery
                bind_delivery(session,settings,source_event_id,delivery)
            change=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
                CoachAction.idempotency_key==source_event_id,CoachAction.action_type=='telegram_change'))
            if change:change.proposal={**change.proposal,'preview_delivery_job_id':delivery.job_id}
            session.delete(envelope);session.commit()
            from .routine import explicit_rest_day
            return {'ok':True,'action_reply':True,'rest_day_saved':explicit_rest_day(text),'delivery_job_id':delivery.job_id}
    privacy_mode=text.strip().lower()
    from .conversation import social_kind
    kind=social_kind(text)
    if kind and not (pending_action and privacy_mode in {'yes','no'}):
        result=await _answer_recall(session,settings,source_event_id,text,sender_id,envelope,
            preferences['private_telegram_recall'],conversation_kind=kind,occurred_at=occurred_at)
        return {**result,'greeting':kind=='greeting','conversational':True}
    if privacy_mode in {'turn off private recall','disable private recall','turn on private recall','enable private recall'}:
        from .routine import save_routine
        current=routine_preferences(session,settings)
        current['private_telegram_recall']=privacy_mode.startswith(('turn on','enable'))
        save_routine(session,settings,current,profile.revision)
        queue_private_reply(session,settings,source_event_id,
            'Private recall is '+('enabled for this owner-only Telegram chat.' if current['private_telegram_recall'] else 'disabled by default. Use private recall followed by a question to authorize one request.'))
        session.delete(envelope);session.commit()
        return {'ok':True,'privacy_preference_saved':True}
    from .routine import explicit_rest_day
    rest_day=explicit_rest_day(text)
    if rest_day is not None and not pending_action and not message.get('forward_origin'):
        from .permissions import policy
        if not policy(session,settings).explicit_logging:
            queue_private_reply(session,settings,source_event_id,'Logging is disabled. No rest-day entry was saved.')
            session.delete(envelope);session.commit()
            return {'ok':True,'logging_disabled':True}
        from .owner_lock import lock_owner
        from ..operational_time import policy_date_for
        profile=lock_owner(session,settings.user_id)
        day=policy_date_for(occurred_at,timezone_name,settings)
        data={**profile.profile_data}
        if rest_day:data['rest_day_operational_date']=day.isoformat()
        elif data.get('rest_day_operational_date')==day.isoformat():data.pop('rest_day_operational_date',None)
        profile.profile_data=data
        event,_=create_event(session,EventCreate(source='telegram',source_event_id=source_event_id,
            event_type='routine.rest_day' if rest_day else 'routine.rest_day_cancelled',
            occurred_at_utc=occurred_at,source_timezone=timezone_name,operational_timezone=timezone_name,
            privacy_class=PrivacyClass.NON_SENSITIVE,payload={'rest_day':rest_day,
                'safe_summary':'Rest-day preference recorded','envelope_id':envelope.envelope_id},confidence=1),settings)
        reply=('Rest day noted for this reporting day. No XP was added. Planning and completion prompts are paused; missing ratings stay optional. Existing Calendar entries are unchanged.' if rest_day else
            'Rest-day pause removed for this reporting day. Existing Calendar entries and recorded XP are unchanged.')
        store_private_turn(session,settings,source_event_id,'user',text,event.event_id)
        store_private_turn(session,settings,source_event_id,'assistant',reply,event.event_id)
        delivery=queue_private_reply(session,settings,source_event_id,reply,event.event_id)
        session.commit()
        return {'ok':True,'rest_day_saved':rest_day,'event_id':event.event_id,'delivery_job_id':delivery.job_id}
    note_confirmation=text.strip().lower().rstrip('.!') in {"confirm", "confirm it", "yes", "approve", "yes save it", "yes, save it", "yes save that note", "yes, go ahead", "yes go ahead"}
    if pending_action and note_confirmation:
        from .telegram_actions import pending_action as pending_change,action_data
        other=pending_change(session,settings)
        if other and action_data(other,settings):
            queue_private_reply(session,settings,source_event_id,'Both a note preview and another change are waiting. Please cancel the other change or confirm the intended preview explicitly; nothing was saved.')
            session.delete(envelope);session.commit()
            return {'ok':True,'ambiguous_confirmation':True}
        reply_id=(message.get('reply_to_message') or {}).get('message_id')
        preview_job=session.get(ProjectionOutbox,pending_action.proposal.get('preview_delivery_job_id')) if pending_action.proposal.get('preview_delivery_job_id') else None
        if reply_id and (not preview_job or reply_id not in preview_job.payload.get('message_ids',[])):
            queue_private_reply(session,settings,source_event_id,'Please confirm the exact Obsidian preview, not a different quoted message. Nothing was saved.')
            session.delete(envelope);session.commit()
            return {'ok':True,'wrong_preview':True}
        from .permissions import policy,policy_fingerprint
        current_policy=policy(session,settings)
        if (not current_policy.note_changes or
            pending_action.proposal.get('policy_fingerprint',policy_fingerprint(session,settings) if current_policy.version==1 else '') != policy_fingerprint(session,settings)):
            pending_action.status='expired'
            queue_private_reply(session,settings,source_event_id,'Permissions changed. This note preview must be prepared again; nothing was saved.')
            session.delete(envelope);session.commit()
            return {'ok':True,'permission_revoked':True}
        source_id = str(pending_action.proposal.get("source_event_id", ""))
        write_envelope = session.scalar(
            select(EncryptedEnvelope).where(
                EncryptedEnvelope.source == source_name('telegram_obsidian_write'),
                EncryptedEnvelope.source_event_id == source_id,
            )
        )
        if write_envelope is None:
            session.delete(envelope)
            session.commit()
            await send_message(settings, sender_id, "That Obsidian preview is no longer available. Please send the save request again.")
            return {"ok": True, "action_missing": True}
        pending_action.status = "confirmed"
        pending_action.confirmed_at = datetime.now(timezone.utc)
        queue_projection(
            session,
            event_id=None,
            user_id=settings.user_id,
            target="obsidian",
            job_type="obsidian_write",
            payload={"envelope_id": write_envelope.envelope_id, "action_id": pending_action.action_id},
            dedupe_key=f"obsidian-write:{pending_action.action_id}",
        )
        session.delete(envelope)
        session.commit()
        await send_message(settings, sender_id, "Confirmed. Queued for online saving; device download happens on its next sync." if settings.cloud_vault_materialization_enabled else "Confirmed. The Obsidian write is queued safely; I’ll report the materialized note when the worker reconnects.")
        return {"ok": True, "action": "obsidian_write", "confirmed": True, "action_id": pending_action.action_id}
    if pending_action and text.strip().lower() in {"cancel", "cancel it", "no", "reject"}:
        pending_action.status = "cancelled"
        source_id = str(pending_action.proposal.get("source_event_id", ""))
        write_envelope = session.scalar(
            select(EncryptedEnvelope).where(
                EncryptedEnvelope.source == source_name('telegram_obsidian_write'),
                EncryptedEnvelope.source_event_id == source_id,
            )
        )
        if write_envelope:
            session.delete(write_envelope)
        session.delete(envelope)
        session.commit()
        await send_message(settings, sender_id, "Cancelled. Nothing was written to Obsidian.")
        return {"ok": True, "action": "obsidian_write", "cancelled": True}

    save_content = requested_save(text)
    if save_content:
        if pending_action and pending_action.proposal.get("source_event_id") != source_event_id:
            session.delete(envelope)
            session.commit()
            await send_message(settings, sender_id, "An Obsidian write preview is already waiting. Reply `confirm` or `cancel` before starting another one.")
            return {"ok": True, "action": "obsidian_write", "requires_confirmation": True, "action_id": pending_action.action_id}
        if pending_action and pending_action.proposal.get("source_event_id") == source_event_id:
            session.delete(envelope)
            session.commit()
            await send_message(settings, sender_id, "That Obsidian preview is already waiting. Reply `confirm` to write it or `cancel` to discard it.")
            return {"ok": True, "action": "obsidian_write", "requires_confirmation": True, "action_id": pending_action.action_id, "duplicate": True}
        try:
            action, write_envelope = _create_obsidian_write_proposal(
                session,
                settings,
                source_event_id=source_event_id,
                text=save_content,
                occurred_at=occurred_at,
                profile=profile,
            )
        except (OSError, ValueError) as exc:
            session.delete(envelope)
            session.commit()
            await send_message(settings, sender_id, "I couldn’t prepare that Obsidian write. Its target or content did not pass validation.")
            return {"ok": True, "action": "obsidian_write", "error": "invalid_proposal"}
        session.delete(envelope)
        session.commit()
        proposal = action.proposal
        await send_message(
            settings,
            sender_id,
            "Obsidian write preview (not saved yet):\n"
            f"Target: {proposal['target_note']}\n"
            f"Privacy: {proposal['privacy_class']}\n"
            f"Worker: {'online' if proposal['worker_online'] else 'offline; queued after reconnect'}\n"
            f"Text: {save_content}\n\nReply `confirm` within 30 minutes to write this exact text or `cancel` to discard it.",
        )
        return {"ok": True, "action": "obsidian_write", "requires_confirmation": True, "action_id": action.action_id}

    explicit_private, recall_text = _private_recall_request(text)
    # Consent for encrypted conversation history does not depend on the optional
    # private-note index being configured. Each read tool still enforces access.
    private_allowed = preferences['private_telegram_recall']
    if _looks_private(text) and not explicit_private and not private_allowed:
        session.delete(envelope)
        session.commit()
        await send_message(
            settings,
            sender_id,
            "This may require private context. Reply with `private recall <your question>` to search it, or send `private recall` and I’ll guide you.",
        )
        return {"ok": True, "private_recall_suggested": True}
    if explicit_private and not recall_text:
        session.delete(envelope)
        session.commit()
        await send_message(settings, sender_id, "What should I search privately? For example: `private recall what did I write about my sleep last week?`")
        return {"ok": True, "private_recall_guided": True}

    from .assistant_actions import change_requested
    if explicit_private or _looks_like_recall(text) or change_requested(text):
        if explicit_private and not private_memory_available(settings):
            session.delete(envelope)
            session.commit()
            await send_message(settings, sender_id, "Private recall is not configured on the Core yet. Dashboard-safe recall still works; I’ll tell you when private indexing is ready.")
            return {"ok": True, "private_recall": False, "unavailable": True}
        return await _answer_recall(session,settings,source_event_id,recall_text if explicit_private else text,
            sender_id,envelope,explicit_private or private_allowed)

    try:
        recent_user_messages = [r for r in owned_conversations(session, settings.user_id, 40) if r.role=='user' and r.privacy_class=='non_sensitive']
        prior_sleep_state = state_from_messages(
            ({"timestamp": item.created_at, "content": item.content} for item in recent_user_messages), occurred_at
        )
        from .turns import interpret_once
        result = await interpret_once(session, settings, source_event_id, text,
            occurred_at=occurred_at, source_timezone=timezone_name)
        interpretation = result.interpretation
        if combine_privacy(interpretation.privacy_class, deterministic_privacy(text)) == PrivacyClass.LOCAL_ONLY:
            from .restricted_intake import quarantine
            result = quarantine(session, settings, source_event_id,
                json.dumps({'telegram_update': update, 'voice_transcript': text}).encode(),
                external_processing=not result.degraded or source_kind.endswith('_voice_transcript'))
            session.commit()
            return result
        if interpretation.journal_entry and settings.telegram_semantic_journals_enabled:
            from .telegram_checkins import handle as handle_checkin
            checkin=await handle_checkin(session,settings,message,text,source_event_id,occurred_at,
                timezone_name,envelope,interpretation_result=result)
            if checkin:return checkin
        if settings.telegram_operation_state_enabled and interpretation.actions:
            from .commitment_dialogue import handle as handle_operation
            operation=handle_operation(session,settings,message,text,source_event_id,timezone_name,actions=interpretation.actions)
            if operation:
                # Shared facts are independent; never execute a completion twice.
                from .telegram_facts import explicit_facts
                facts=explicit_facts(session,settings,message,text,source_event_id,occurred_at,timezone_name,skip_completions=True)
                if facts:operation+='\n'+facts
                if interpretation.commitments:
                    from .telegram_actions import preview_action
                    _,preview=preview_action(session,settings,source_event_id,interpretation,owner_text=text,message=message)
                    operation+='\n'+preview
                store_private_turn(session,settings,source_event_id,'user',text,occurred_at=occurred_at)
                store_private_turn(session,settings,source_event_id,'assistant',operation)
                delivery=queue_private_reply(session,settings,source_event_id,operation)
                from .commitment_dialogue import bind_delivery
                bind_delivery(session,settings,source_event_id,delivery)
                change=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
                    CoachAction.action_type=='telegram_change',CoachAction.idempotency_key==source_event_id))
                if change:change.proposal={**change.proposal,'preview_delivery_job_id':delivery.job_id}
                session.delete(envelope);session.commit()
                return {'ok':True,'typed_operations':True,'delivery_job_id':delivery.job_id}
        from .turn_accounting import completed_parts,retain_remainder,residual_question
        part_receipts=completed_parts(session,settings,source_event_id,text,interpretation)
        question=residual_question(interpretation,text)
        if interpretation.unhandled_text and not question:
            part_receipts.append(retain_remainder(session,settings,source_event_id,interpretation.unhandled_text))
        if part_receipts:
            if interpretation.commitments:
                from .telegram_actions import preview_action
                action,preview=preview_action(session,settings,source_event_id,interpretation,owner_text=text,message=message)
                part_receipts.append(preview)
            reply='\n'.join(part_receipts)
            if question:
                return await _answer_recall(session,settings,source_event_id,question,sender_id,envelope,
                    private_allowed,prefix=reply,original_text=text)
            store_private_turn(session,settings,source_event_id,'user',text)
            store_private_turn(session,settings,source_event_id,'assistant',reply)
            delivery=queue_private_reply(session,settings,source_event_id,reply)
            if interpretation.commitments and action:
                action.proposal={**action.proposal,'preview_delivery_job_id':delivery.job_id}
            session.delete(envelope);session.commit()
            return {'ok':True,'compound_receipt':True,'delivery_job_id':delivery.job_id}
        if interpretation.intent=='chat' and not (interpretation.metrics or interpretation.facts or interpretation.commitments or interpretation.activity_status):
            # The interpreter already reasoned over history. Do not spend on a
            # second model request or turn casual conversation into an activity.
            from .conversation_contract import read_only_response
            reply=read_only_response(_clean_privacy_decoration(interpretation.assistant_reply))
            store_private_turn(session,settings,source_event_id,'user',text,occurred_at=occurred_at)
            store_private_turn(session,settings,source_event_id,'assistant',reply)
            delivery=queue_private_reply(session,settings,source_event_id,reply)
            delivery.payload={**delivery.payload,'reply_mode':'basic' if result.degraded else 'model','conversation_kind':'chat',
                'fallback_category':'interpretation_unavailable' if result.degraded else None}
            session.delete(envelope);session.commit()
            return {'ok':True,'conversational':True,'reply_mode':'basic' if result.degraded else 'model'}
        if interpretation.intent in {'recall','analysis'}:
            return await _answer_recall(session,settings,source_event_id,text,sender_id,envelope,private_allowed)
        if interpretation.intent == 'action' or interpretation.commitments:
            return await _preview_natural_action(session,settings,source_event_id,text,sender_id,envelope,interpretation)
        from .permissions import policy
        if not policy(session,settings).explicit_logging:
            queue_private_reply(session,settings,source_event_id,'Activity and rating logging is disabled in your assistant permissions. Nothing was logged; you can change that setting in the dashboard.')
            session.delete(envelope);session.commit()
            return {'ok':True,'logging_disabled':True}
        activity = _activity_payload(interpretation,text)
        if not (activity.get('status') or interpretation.metrics or interpretation.facts or interpretation.context_labels
                or re.search(r'\b(?:going to sleep|woke|awake|woken)\b',text,re.I)):
            from .conversation_contract import read_only_response
            reply=read_only_response(_clean_privacy_decoration(interpretation.assistant_reply))
            store_private_turn(session,settings,source_event_id,'user',text,occurred_at=occurred_at)
            store_private_turn(session,settings,source_event_id,'assistant',reply)
            queue_private_reply(session,settings,source_event_id,reply)
            session.delete(envelope);session.commit()
            return {'ok':True,'conversational':True,'no_activity_logged':True}
        interpretation.privacy_class = combine_privacy(interpretation.privacy_class, deterministic_privacy(text))
        if interpretation.privacy_class != PrivacyClass.LOCAL_ONLY:
            interpretation.privacy_class = PrivacyClass.SENSITIVE
        sleep_reply = immediate_sleep_reply(text, prior_sleep_state)
        if sleep_reply:
            interpretation.assistant_reply = sleep_reply
            if 'sleep' in text.lower():
                profile.profile_data = {**profile.profile_data,'sleep_until':(occurred_at+timedelta(hours=8)).isoformat()}
        elif re.search(r"\b(?:woke|awake|woken)\b",text,re.I):
            profile.profile_data = {k:v for k,v in profile.profile_data.items() if k!='sleep_until'}
        event, created = create_event(
            session,
            EventCreate(
                source=source_name('telegram'),
                source_event_id=source_event_id,
                event_type=interpretation.event_type,
                occurred_at_utc=interpretation.occurred_at or occurred_at,
                source_timezone=timezone_name,
                operational_timezone=timezone_name,
                privacy_class=interpretation.privacy_class,
                payload={
                    "safe_summary": interpretation.safe_summary,
                    **activity,
                    "metric_names": [item.name for item in interpretation.metrics],
                    "fact_predicates": [item.predicate for item in interpretation.facts],
                    "requires_confirmation": interpretation.requires_confirmation,
                    "requested_action": interpretation.requested_action,
                    "source_kind": source_kind,
                },
                confidence=interpretation.confidence,
            ),
            settings,
        )
        if created:
            apply_interpretation(session, event, interpretation)
            pulse = _pulse_from_text(text, source_event_id, occurred_at, timezone_name)
            if pulse:
                record_daily_pulse(session, pulse, settings)
            for index, label in enumerate(interpretation.context_labels):
                record_context_observation(
                    session,
                    ContextObservationIn(
                        factor_key=label.factor_key,
                        intensity=label.intensity,
                        occurred_at=occurred_at,
                        source=source_name('telegram'),
                        source_reference=f"{source_event_id}:context:{index}",
                        evidence_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        confidence=label.confidence,
                    ),
                    settings,
                )
        if (
            interpretation.privacy_class == PrivacyClass.SENSITIVE
            and settings.private_recall_enabled
            and settings.private_index_encryption_key
        ):
            try:
                upsert_private_document(
                    session,
                    settings,
                    document_id=source_event_id,
                    source=source_name('telegram'),
                    source_event_id=source_event_id,
                    content=text,
                    revision=1,
                    document_type="telegram_memory",
                    occurred_at=occurred_at,
                )
            except (PrivateMemoryUnavailable, ValueError):
                # The Windows envelope remains the recovery path when the
                # optional private index is not configured or a record is
                # malformed.  Never fail normal logging because of indexing.
                pass
        envelope.privacy_class = interpretation.privacy_class.value
        envelope.status = 'awaiting_windows'
        interpretation.assistant_reply='Recorded in Ahsan OS. Free-form details are retained encrypted; this is not an Obsidian device-download receipt.'
        if activity.get('status'):
            from .scoring import xp_receipt
            interpretation.assistant_reply += '\n'+xp_receipt(session,event)
        store_private_turn(session,settings,source_event_id,'user',text,event.event_id)
        store_private_turn(session,settings,source_event_id,'assistant',interpretation.assistant_reply,event.event_id)
        delivery = queue_private_reply(session,settings,source_event_id,interpretation.assistant_reply,event.event_id)
        delivery.payload={**delivery.payload,'envelope_id':envelope.envelope_id}
        session.commit()

        return {
            "ok": True,
            "event_id": event.event_id,
            "privacy_class": interpretation.privacy_class.value,
            "degraded": result.degraded,
        }
    except HTTPException:
        raise
    except Exception:
        session.rollback()
        stored = session.scalar(
            select(EncryptedEnvelope).where(
                EncryptedEnvelope.source == source_name('telegram'),
                EncryptedEnvelope.source_event_id == source_event_id,
            )
        )
        if stored:
            stored.status = "processing_failed"
            stored.attempts += 1
        record_connection(
            session,
            "telegram",
            status="error",
            failure_category="processing_or_delivery_failure",
        )
        session.commit()
        raise

def _activity_payload(interpretation,text):
    status = interpretation.activity_status
    affirmative=bool(re.search(r'\b(?:completed|finished|done|did|walked|studied|exercised|reviewed|reflected|achieved|closed|passed|practised|practiced)\b',text,re.I))
    negative=bool(re.search(r"\b(?:didn't|haven't|not|never|will|going to|planning|maybe)\b",text,re.I))
    if status=='completed' and (not affirmative or negative or '?' in text):
        interpretation.activity_status=None
        interpretation.award_category=None
        interpretation.event_type='activity.logged'
        interpretation.assistant_reply='Entry retained. No completion XP was awarded because a completed activity was not explicit in this message.'
        return {}
    if status is None and interpretation.event_type.startswith('completion.') and re.search(r"\b(?:completed|finished|done)\b",text,re.I) and not re.search(r"\b(?:not|didn't|haven't|will|going to)\b",text,re.I):
        status = 'completed'
    pillar = interpretation.pillar
    if not pillar:
        from .metric_resolution import normalize_measurement
        for metric in interpretation.metrics:
            row = normalize_measurement({'name':metric.name,'value':metric.value_number,'unit':metric.unit,'pillar':'unknown'})
            if row['pillar']=='ca_studies':
                pillar = 'ca_studies'
                break
    if not pillar:
        pillar = 'personal'
    if status is None:
        return {}
    measured=bool(interpretation.measured_activity) and any(m.name in {'workout_minutes','recovery_minutes'}
        and isinstance(m.value_number,(int,float)) and m.value_number>0 for m in interpretation.metrics)
    payload = {'status':status,'pillar':pillar,'measured':measured}
    if status=='completed':
        payload['evidence']=hashlib.sha256(text.encode()).hexdigest()
        payload['evidence_kind']='self_reported'
        category = interpretation.award_category or ('completion' if interpretation.event_type.startswith('completion.') else None)
        if category:
            interpretation.event_type={'completion':'completion.verified','outcome':'outcome.achieved',
                'capacity':'capacity.completed','review':'review.completed'}[category]
    return payload


async def _answer_recall(session,settings,source_event_id,text,sender_id,envelope,private,*,conversation_kind=None,occurred_at=None,prefix='',original_text=None):
    from .permissions import policy
    if not policy(session,settings).read_records:
        queue_private_reply(session,settings,source_event_id,prefix+'\nReading workspace records is disabled in your assistant permissions. No stored records were retrieved.')
        session.delete(envelope);session.commit()
        return {'ok':True,'reading_disabled':True}
    if len(text)>4000:
        queue_private_reply(session,settings,source_event_id,'This request is retained encrypted, but is too long for the bounded assistant. Please shorten the question to 4,000 characters. Nothing was changed.')
        envelope.status='question_too_long';session.commit()
        return {'ok':True,'question_too_long':True}
    query = AssistantQuery(message=text,channel='telegram',private_recall=private,
        conversation_id=str(sender_id),source_event_id=source_event_id,requested_scope='private' if private else 'safe',
        history=history_messages(session,settings,private=private))
    if conversation_kind=='greeting':
        from .conversation import proactive_safe
        query.history=[turn for turn in query.history if proactive_safe(turn['content'])]
    from .conversation import continuity_context,social_context
    if conversation_kind:
        context=social_context(session,settings,conversation_kind,private_authorized=private)
    else:
        context = assistant_context(session,query,settings)
        context['continuity']=continuity_context(session,settings,private_authorized=private)
        context['private_context_used']=context.get('private_context_used') or context['continuity']['private_context_used']
    from .dialogue import context as dialogue_context
    context['continuity']['dialogue']=dialogue_context(session,settings,private_authorized=private)
    context['private_context_used']=context.get('private_context_used') or bool(private and query.history)
    turn_identity='turn:'+hashlib.sha256((settings.user_id+':'+source_event_id).encode()).hexdigest()
    if session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.action_type=='telegram_turn_plan',CoachAction.idempotency_key==turn_identity)):
        context['model_round_budget']=2
    reply = smart_coach_reply(session,query,context,settings)
    from .conversation_contract import read_only_response
    reply=read_only_response(_clean_privacy_decoration(reply))
    if context.get('proposed_action') and not prefix:
        if context['proposed_action'].get('operation')=='obsidian_save' and settings.telegram_semantic_notes_enabled:
            return await _semantic_note_preview(session,settings,source_event_id,text,envelope)
        from .assistant_actions import preview_structured
        preview=preview_structured(session,settings,source_event_id,text,context['proposed_action'])
        if preview:reply=preview
    else:
        from .assistant_actions import change_requested
        if change_requested(text):reply='Nothing has been changed. '+reply
    # Reading ordinary conversation history is audited privately, but does not
    # merit a badge on every greeting or acknowledgement. Label actual retained
    # note/explanation evidence only, not the channel's permission to recall it.
    # Authorization and private-access auditing remain server-side. A repeated
    # privacy banner is not a useful source citation or a security boundary.
    if prefix:reply=prefix+'\n\n'+reply
    audit,_ = record_recall_audit(session,settings,source_event_id=source_event_id,query=text,
        tools_used=context.get('tools_used',[]),private_context_used=bool(context.get('private_context_used')),
        response=reply,date_from=date.fromisoformat(context['range']['start']),date_to=date.fromisoformat(context['range']['end']))
    audit.status='queued'
    store_private_turn(session,settings,source_event_id,'user',original_text or text,occurred_at=occurred_at)
    store_private_turn(session,settings,source_event_id,'assistant',reply)
    delivery = queue_private_reply(session,settings,source_event_id,reply)
    change=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,
        CoachAction.idempotency_key==source_event_id,CoachAction.action_type=='telegram_change'))
    if change:change.proposal={**change.proposal,'preview_delivery_job_id':delivery.job_id}
    session.delete(envelope)
    delivery.payload={**delivery.payload,'recall_audit_id':audit.audit_id,
        'reply_mode':context.get('reply_mode','basic'),'conversation_kind':conversation_kind,
        'fallback_category':context.get('fallback_category')}
    session.commit()
    return {'ok':True,'recall':True,'private_context_used':bool(context.get('private_context_used')),
        'tools_used':context.get('tools_used',[]),'coverage':context.get('coverage'),
        'freshness':context.get('freshness'),'evidence':context.get('data',{}).get('recent_events',[]),
        'suggested_command':None,'audit_id':audit.audit_id,'reply_mode':context.get('reply_mode','basic')}


def _clean_privacy_decoration(text):
    text=re.sub(r'(?m)^\s*🔒\s*$', '',text)
    text=re.sub(r'^\s*From private workspace context:\s*\n?', '',text,flags=re.I)
    return re.sub(r'^\s*🔒\s*Private[- ]context recall[^\n]*\n?', '',text,flags=re.I).strip()


async def _preview_natural_action(session,settings,source_event_id,text,sender_id,envelope,interpretation):
    if interpretation.requested_action=='obsidian_save' and settings.telegram_semantic_notes_enabled:
        return await _semantic_note_preview(session,settings,source_event_id,text,envelope)
    from .telegram_actions import preview_action
    from .telegram_references import request_message
    if settings.telegram_operation_state_enabled and (interpretation.actions or interpretation.requested_action in {'complete','completion','commitment_complete','remove','commitment_remove'}):
        from .commitment_dialogue import handle as handle_operation
        from ..schemas import TurnAction
        actions=interpretation.actions or [TurnAction(operation='commitment_complete' if interpretation.requested_action in {'complete','completion','commitment_complete'} else 'commitment_remove',
            source_span=text,target=c.title) for c in interpretation.commitments]
        from .telegram_references import request_message
        reply=handle_operation(session,settings,request_message(session,settings,source_event_id) or {},text,
            source_event_id,settings.operational_timezone,actions=actions)
        if reply:
            store_private_turn(session,settings,source_event_id,'user',text)
            store_private_turn(session,settings,source_event_id,'assistant',reply)
            delivery=queue_private_reply(session,settings,source_event_id,reply)
            from .commitment_dialogue import bind_delivery
            bind_delivery(session,settings,source_event_id,delivery)
            session.delete(envelope);session.commit()
            return {'ok':True,'typed_operations':True,'delivery_job_id':delivery.job_id}
    if _pending_obsidian_action(session,settings):
        reply='An Obsidian preview is waiting. Please confirm or cancel it before another change.'
        action=None
    elif not interpretation.commitments and interpretation.requested_action not in {'undo','archive','undo_last_log'}:
        return await _answer_recall(session,settings,source_event_id,text,sender_id,envelope,
            routine_preferences(session,settings)['private_telegram_recall'])
    else:
        action,reply=preview_action(session,settings,source_event_id,interpretation,owner_text=text,
            message=request_message(session,settings,source_event_id) or {})
    store_private_turn(session,settings,source_event_id,'user',text)
    store_private_turn(session,settings,source_event_id,'assistant',reply)
    delivery=queue_private_reply(session,settings,source_event_id,reply)
    if action:
        action.proposal={**action.proposal,'preview_delivery_job_id':delivery.job_id}
    envelope.status='action_preview'
    session.commit()
    return {'ok':True,'requires_confirmation':True,'action_id':action.action_id if action else None}


async def _semantic_note_preview(session,settings,source_id,text,envelope,*,prefix=''):
    from .telegram_references import request_message
    from .telegram_notes import handle
    from ..models import Profile,utc_now
    message=request_message(session,settings,source_id)
    if not message:
        queue_private_reply(session,settings,source_id,'Which original message should I save? Reply to it so I can prepare an exact Obsidian preview. Nothing was saved.')
        session.delete(envelope);session.commit()
        return {'ok':True,'clarification_required':True}
    return await handle(session,settings,message,text,source_id,utc_now(),
        session.get(Profile,settings.user_id),envelope,semantic_save=True,prefix=prefix)


@bounded_turn
async def process_telegram_update(session,settings,raw_body):
    # A durable claim prevents concurrent webhook retries from spending or logging twice.
    from ..models import JobRun
    from sqlalchemy.exc import IntegrityError
    if len(raw_body)>1_048_576:
        raise HTTPException(413,'Telegram update exceeds the supported size')
    try:
        update=json.loads(raw_body)
    except (ValueError,UnicodeDecodeError):
        raise HTTPException(400,'Invalid Telegram update')
    message=_message_from_update(update)
    if update.get('callback_query'):
        from .accountability import callback
        try:result=callback(session,settings,update)
        except ValueError:
            session.rollback();return {'ok':True,'callback_unavailable':True}
        session.commit();return {'ok':True,'notification_control':result}
    if not message:
        return {'ok':True,'ignored':True}
    sender=(message.get('from') or {}).get('id')
    chat=message.get('chat') or {}
    if sender!=settings.telegram_allowed_user_id or chat.get('id')!=sender or chat.get('type','private')!='private':
        return {'ok':True,'ignored':True}
    update_id=update.get('update_id')
    if not isinstance(update_id,int):
        return {'ok':True,'ignored':True}
    receipt_id=str(uuid.uuid5(uuid.NAMESPACE_URL,f'ahsan-{channel()}:{settings.user_id}:{update_id}'))
    receipt=session.get(JobRun,receipt_id)
    if receipt and receipt.detail.get('request_hash') != hashlib.sha256(raw_body).hexdigest():
        raise HTTPException(409,'Telegram update identity was reused with different content')
    if receipt and receipt.status in {'completed','processing'}:
        from ..operational_time import ensure_aware
        if receipt.status=='completed' or datetime.now(timezone.utc)-ensure_aware(receipt.started_at)<timedelta(minutes=5):
            return {'ok':True,'duplicate':True,'event_id':receipt.detail.get('event_id')}
    if receipt is None:
        receipt=JobRun(run_id=receipt_id,job_name=channel()+'_request',status='processing',
            detail={'owner':settings.user_id,'update_id':update_id,'request_hash':hashlib.sha256(raw_body).hexdigest()})
        session.add(receipt)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return {'ok':True,'duplicate':True}
    else:
        receipt.status='processing';receipt.started_at=datetime.now(timezone.utc);session.commit()
    try:
        result=await _process_telegram_update(session,settings,raw_body)
        if not result.get('ignored') and not result.get('greeting') and result.get('privacy_class')!='local_only':
            from .dialogue import record_result
            record_result(session,settings,message_identity(settings,update_id),result,message=message)
        if message.get('voice') and not result.get('voice_unavailable') and not result.get('question_too_long'):
            from .voice_status import update as voice_update
            voice_update(session,settings,message_identity(settings,update_id),'processed')
        receipt.status='completed';receipt.finished_at=datetime.now(timezone.utc)
        receipt.detail={**receipt.detail,'event_id':result.get('event_id')}
        record_connection(session,channel(),status='connected',success=False,
            details={'last_update_received_at':datetime.now(timezone.utc).isoformat()})
        session.commit()
        return result
    except Exception as exc:
        session.rollback()
        receipt=session.get(JobRun,receipt_id)
        from openai import OpenAIError,APITimeoutError
        from .voice_status import identity as voice_identity,update as voice_update
        voice=session.get(JobRun,voice_identity(settings,message.get('message_id'))) if message.get('voice') else None
        if isinstance(exc,OpenAIError) and voice and voice.status=='transcribed':
            category=getattr(exc,'failure_category','interpretation_timeout' if isinstance(exc,APITimeoutError) else 'interpretation_unavailable')
            voice_update(session,settings,message_identity(settings,update_id),'transcribed_unprocessed',category)
            queue_private_reply(session,settings,message_identity(settings,update_id),
                'Your voice note was transcribed, but I could not finish interpreting it. The transcript is retained encrypted. '
                'I am not claiming any further changes were saved. Reply to the voice note with “What did I say?” to read the transcript, '
                'or send the specific request as text. This failed interpretation will not be retried automatically.')
            if receipt:
                receipt.status='completed';receipt.finished_at=datetime.now(timezone.utc)
                receipt.detail={**receipt.detail,'voice_outcome':'transcribed_unprocessed','failure_category':category}
            session.commit()
            return {'ok':True,'voice_interpretation_unavailable':True}
        if isinstance(exc,OpenAIError) and message.get('text'):
            category=getattr(exc,'failure_category','interpretation_timeout' if isinstance(exc,APITimeoutError) else 'interpretation_unavailable')
            queue_private_reply(session,settings,message_identity(settings,update_id)+':processing-failure',
                'I received your message, but AI processing '+('timed out' if isinstance(exc,APITimeoutError) else 'was unavailable')+
                ' before I could finish. The original request is retained encrypted. '
                'This is not confirmation that all requested changes were saved; earlier completed steps may exist. '
                'I will not blindly replay the whole message. Please reply with the specific part you want checked or continued.')
            if receipt:
                receipt.status='blocked';receipt.finished_at=datetime.now(timezone.utc)
                receipt.detail={**receipt.detail,'failure_category':category,'failure_receipt_queued':True}
            session.commit()
            return {'ok':True,'processing_unavailable':True}
        if receipt:
            receipt.status='failed';receipt.finished_at=datetime.now(timezone.utc)
            receipt.detail={**receipt.detail,'failure_category':type(exc).__name__}
            session.commit()
        raise HTTPException(503,'Processing is temporarily unavailable; the encrypted request is retained') from None

