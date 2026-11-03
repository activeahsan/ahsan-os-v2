from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import select, or_, cast, String, BigInteger

from .connectors.google import append_event_to_sheet, reconcile_calendar, reconcile_sheet_corrections, upsert_calendar_event, CalendarConflict
from .database import SessionLocal, create_schema
from .models import Commitment, ConnectionStatus, Event, ProjectionOutbox, JobRun, utc_now
from .services.checkins import schedule_due_checkins
from .services.behavioral import seed_behavioral_registry
from .services.connections import record_connection
from .services.retention import process_envelope_retention
from .services.reporting import process_report_schedule
from .services.scoring import award_for_event
from .services.telegram import send_message
from .settings import get_settings


logger = logging.getLogger("ahsan_os.worker")


def _authorization_failure(exc: Exception) -> bool:
    """Auth failures need user consent, not an endless retry loop."""
    from .services.provider_failures import google_failure
    failure=google_failure(exc)
    if failure:return failure.category=='authorization_required'
    text = str(exc).lower()
    name = type(exc).__name__.lower()
    return (
        "refresherror" in name
        or "invalid_grant" in text
        or "token has been expired" in text
        or "token has been revoked" in text
        or "unauthorized_client" in text
        or "authorization is required" in text
        or "401" in text
        or 'insufficient authentication scopes' in text
        or 'insufficientpermissions' in text
    )


def _backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(3600, 2 ** min(attempts, 10)))


def requeue_stale_jobs(session, *, stale_after: timedelta = timedelta(minutes=10), user_id=None, chat_id=None, not_before=None) -> int:
    cutoff = utc_now() - stale_after
    jobs = list(
        session.scalars(
            select(ProjectionOutbox).where(
                or_(ProjectionOutbox.user_id==user_id,
                    ProjectionOutbox.user_id.is_(None) & ProjectionOutbox.event_id.in_(select(Event.event_id).where(Event.user_id==user_id)),
                    ProjectionOutbox.user_id.is_(None) & ProjectionOutbox.event_id.is_(None) &
                    (chat_id is not None) & (cast(ProjectionOutbox.payload['chat_id'].as_string(),String)==str(chat_id))) if user_id else True,
                ProjectionOutbox.status == "processing",
                ProjectionOutbox.created_at >= not_before if not_before is not None else True,
                ProjectionOutbox.locked_at < cutoff,
            )
        )
    )
    for job in jobs:
        job.status = "blocked" if job.target in {'telegram','workspace_document'} else "pending"
        job.available_at = utc_now()
        job.locked_at = None
        job.last_error = "delivery_unknown" if job.target in {'telegram','workspace_document'} else "worker_restart_recovery"
        if job.payload.get('accountability_slots'):
            for identity in job.payload.get('active_accountability_slots',[]):
                slot=session.get(JobRun,identity)
                if slot and slot.detail.get('owner')==job.user_id:slot.status='delivery_unknown'
    session.flush()
    return len(jobs)


def process_one_job(*, only_job_id: str | None = None) -> bool:
    settings = get_settings()
    if settings.worker_execution_mode == 'observe':
        return False
    with SessionLocal() as session:
        # Serialize claims, not provider calls. At most one incoming update per owner
        # can be in-flight; failed/backed-off requests do not block later questions.
        from .services.owner_lock import lock_owner
        lock_owner(session,settings.user_id)
        recovery_action = None
        recovery_ids = None
        expired_recovery_ids = []
        from .services.worker_recovery import DATE_REPAIR_HOLDS, classify
        if settings.worker_execution_mode == 'recover':
            from .services.worker_recovery import authorized, progress
            recovery_action, recovery_ids = authorized(session, settings)
            for identity in list(recovery_ids):
                terminal = session.get(ProjectionOutbox, identity)
                if terminal.status in {'completed', 'cancelled'}:
                    progress(recovery_action, identity, 'completed')
                    recovery_ids.remove(identity)
            if not recovery_ids:
                recovery_action.status = 'completed'
                session.commit()
                return False
            expired_recovery_ids = [identity for identity in recovery_ids
                if classify(session.get(ProjectionOutbox,identity)) == 'expired']
        incoming_busy=bool(session.scalar(select(ProjectionOutbox.job_id).where(
            ProjectionOutbox.user_id==settings.user_id,ProjectionOutbox.target.in_(['telegram_inbound','discord_inbound']),
            ProjectionOutbox.created_at >= settings.worker_jobs_not_before if settings.worker_jobs_not_before is not None else True,
            ProjectionOutbox.status=='processing').limit(1)))
        from sqlalchemy.orm import aliased
        inbound=aliased(ProjectionOutbox)
        from .models import CoachAction
        approved_date_releases=select(CoachAction.action_id).where(CoachAction.user_id==settings.user_id,
            CoachAction.action_type=='date_projection_release',CoachAction.status.in_(['confirmed','completed']))
        earliest_inbound=select(inbound.job_id).where(inbound.user_id==settings.user_id,
            inbound.created_at >= settings.worker_jobs_not_before if settings.worker_jobs_not_before is not None else True,
            inbound.target==('discord_inbound' if settings.notification_channel=='discord' else 'telegram_inbound'),inbound.status=='pending',inbound.available_at<=utc_now())\
            .order_by(cast(inbound.payload['update_id'].as_string(),BigInteger),inbound.created_at,inbound.job_id).limit(1).scalar_subquery()
        job = session.scalar(
            select(ProjectionOutbox)
            .where(
                or_(ProjectionOutbox.user_id==settings.user_id,
                    ProjectionOutbox.user_id.is_(None) & ProjectionOutbox.event_id.in_(select(Event.event_id).where(Event.user_id==settings.user_id)),
                    ProjectionOutbox.user_id.is_(None) & ProjectionOutbox.event_id.is_(None) &
                    (settings.telegram_allowed_user_id is not None) &
                    (cast(ProjectionOutbox.payload['chat_id'].as_string(),String)==str(settings.telegram_allowed_user_id))),
                ProjectionOutbox.status == "pending",
                ProjectionOutbox.job_id == only_job_id if only_job_id is not None else True,
                ProjectionOutbox.created_at >= settings.worker_jobs_not_before if settings.worker_jobs_not_before is not None else True,
                or_(ProjectionOutbox.available_at <= utc_now(),
                    ProjectionOutbox.job_id.in_(expired_recovery_ids)),
                or_(ProjectionOutbox.event_id.is_(None),ProjectionOutbox.event_id.not_in(DATE_REPAIR_HOLDS),
                    ProjectionOutbox.payload['date_projection_release'].as_string().in_(approved_date_releases)),
                ProjectionOutbox.job_id.in_(recovery_ids) if recovery_ids is not None else True,
                ProjectionOutbox.target.not_in(['telegram_inbound','discord_inbound']) if incoming_busy else True,
                or_(ProjectionOutbox.target.not_in(['telegram_inbound','discord_inbound']),ProjectionOutbox.job_id==earliest_inbound),
                ProjectionOutbox.target!='telegram_inbound' if settings.notification_channel!='telegram' else True,
                ProjectionOutbox.target!='discord_inbound' if settings.notification_channel!='discord' else True,
                or_(ProjectionOutbox.target.not_in(['obsidian','vault_index']),
                    ProjectionOutbox.target == 'obsidian' if settings.cloud_vault_materialization_enabled else False,
                    ProjectionOutbox.target == 'vault_index' if settings.cloud_vault_enabled else False),
            )
            .order_by(ProjectionOutbox.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return False
        if job.event_id in DATE_REPAIR_HOLDS:
            from .services.date_projection_release import validate_claim
            if not validate_claim(session,settings,job):
                job.status='blocked';job.last_error='date_projection_release_changed';job.locked_at=None
                session.commit();return True
        if recovery_action:
            from .services.worker_recovery import classify, progress
            if classify(job) == 'expired':
                from .services.scheduler_state import delivery_decision
                job.status = 'cancelled'
                job.last_error = 'notification_expired'
                job.locked_at = None
                delivery_decision(session, job, 'expired', 'useful_window_elapsed')
                progress(recovery_action, job.job_id, 'completed')
                session.commit()
                return True
            progress(recovery_action, job.job_id, 'processing')
        job.status = "processing"
        job.locked_at = utc_now()
        job.attempts += 1
        session.commit()

        try:
            from .services.permissions import policy
            permissions=policy(session,settings)
            disabled=(job.target=='calendar' and not permissions.calendar_changes or
                job.target in {'workspace_document','obsidian'} and job.job_type in {'confirmed_append','obsidian_write'} and not permissions.note_changes or
                job.target=='telegram' and job.payload.get('routine_notification') and not permissions.routine_outreach)
            if disabled:
                job.status='blocked';job.last_error='permission_revoked';job.locked_at=None
                from .services.scheduler_state import delivery_decision
                delivery_decision(session,job,'suppressed','permission_revoked')
                session.commit();return True
            if job.target == 'discord_inbound':
                from .services.discord_intake import process_incoming as process_discord
                asyncio.run(process_discord(session,settings,job))
            elif job.target == 'telegram_inbound':
                from .services.telegram_intake import process_incoming
                asyncio.run(process_incoming(session,settings,job))
            elif job.target == "telegram":
                from .services.telegram_delivery import reply_text
                if job.payload.get('notification_channel','telegram')!=settings.notification_channel or settings.notification_channel=='disabled':
                    job.status='blocked';job.last_error='notification_channel_changed';job.locked_at=None
                    session.commit();return True
                if job.user_id and job.user_id != settings.user_id:
                    raise ValueError('Delivery owner mismatch')
                from .services.accountability import active as accountability_active,cutover,reserve_envelope,ZONE
                if cutover(settings,utc_now()) and (job.job_type=='weekly_report_ready' or job.payload.get('checkin_kind') and job.payload.get('pulse_date','')<settings.accountability_effective_at.astimezone(ZONE).date().isoformat()):
                    job.status='cancelled';job.last_error='legacy_report_notice_superseded';job.locked_at=None
                    session.commit();return True
                if job.job_type=='notification_callback_ack':
                    if settings.notification_channel=='discord':
                        job.payload={**job.payload,'message_ids':asyncio.run(send_message(settings,job.payload['chat_id'],reply_text(job,settings)))}
                        job.status='completed';job.completed_at=utc_now();session.commit();return True
                    from .services.telegram import telegram_api
                    asyncio.run(telegram_api(settings,'answerCallbackQuery',{'callback_query_id':job.payload['callback_query_id'],'text':reply_text(job,settings)}))
                    job.status='completed';job.completed_at=utc_now();session.commit();return True
                if job.payload.get('accountability_slots'):
                    from .services.accountability import preflight,delivered
                    disposition=preflight(session,settings,job)
                    if disposition!='send':
                        job.status='pending' if disposition=='defer' else 'cancelled';job.available_at=utc_now()+timedelta(minutes=15);job.locked_at=None
                        session.commit();return True
                    session.commit()  # Persist reservation before uncertain provider acceptance.
                    disposition=preflight(session,settings,job)
                    if disposition!='send':
                        job.status='pending' if disposition=='defer' else 'cancelled';job.available_at=utc_now()+timedelta(minutes=15);job.locked_at=None;session.commit();return True
                if job.user_id and job.user_id != settings.user_id:
                    raise ValueError('Delivery owner mismatch')
                if job.payload.get('routine_notification'):
                    from .services.scheduler_state import delivery_decision
                    from .services.notification_preflight import refresh
                    current_reason=refresh(session,settings,job,utc_now())
                    if current_reason=='active_conversation':
                        job.status='pending';job.available_at=utc_now()+timedelta(minutes=15);job.locked_at=None
                        delivery_decision(session,job,'deferred',current_reason);session.commit();return True
                    if current_reason:
                        job.status='cancelled';job.last_error=current_reason;job.locked_at=None
                        delivery_decision(session,job,'suppressed',current_reason);session.commit();return True
                    from .services.routine import routine_preferences,is_quiet
                    from .models import Profile
                    from .operational_time import active_timezone,ensure_aware
                    from zoneinfo import ZoneInfo
                    profile=session.get(Profile,settings.user_id)
                    tz=active_timezone(profile.operational_timezone if profile else settings.operational_timezone,
                        profile.travel_timezone if profile else None,profile.travel_until if profile else None)
                    local=utc_now().astimezone(ZoneInfo(tz))
                    preferences=routine_preferences(session,settings)
                    from .operational_time import policy_date_for
                    rest_day=bool(profile and (profile.profile_data or {}).get('rest_day_operational_date')==
                        policy_date_for(utc_now(),tz,settings).isoformat())
                    if rest_day and not job.payload.get('rest_day_optional') and (job.payload.get('checkin_kind') or job.payload.get('cleanup_round')):
                        # Cancel queued nagging rather than deliver an outdated
                        # prompt. Fresh optional ratings can be scheduled next tick.
                        from .models import JobRun
                        job.status='cancelled';job.last_error='rest_day_prompt_suppressed'
                        run=session.get(JobRun,job.payload.get('checkin_run_id')) if job.payload.get('checkin_run_id') else None
                        if run:run.status='suppressed';run.finished_at=utc_now()
                        session.commit();return True
                    expires=job.payload.get('expires_at')
                    if expires and ensure_aware(datetime.fromisoformat(expires))<=utc_now():
                        job.status='cancelled';job.last_error='notification_expired'
                        delivery_decision(session,job,'expired','useful_window_elapsed');session.commit();return True
                    from .services.prayers import preferences as prayer_preferences
                    prayer_policy=prayer_preferences(session,settings)
                    fajr_exception=(job.payload.get('prayer')=='fajr' and prayer_policy.fajr_quiet_exception and 'fajr' in prayer_policy.reminders)
                    if job.payload.get('prayer') and job.payload['prayer'] not in prayer_policy.reminders:
                        job.status='cancelled';job.last_error='prayer_opted_out';session.commit();return True
                    if is_quiet(local,preferences) and not fajr_exception:
                        hour,minute=map(int,preferences['quiet_end'].split(':'))
                        wake=local.replace(hour=hour,minute=minute,second=0,microsecond=0)
                        if wake<=local:wake+=timedelta(days=1)
                        job.status='pending';job.available_at=wake;job.locked_at=None
                        delivery_decision(session,job,'deferred','quiet_hours')
                        session.commit()
                        return True
                    if job.payload.get('checkin_kind') or job.payload.get('anomaly_event_id'):
                        sleeping=(profile.profile_data or {}).get('sleep_until') if profile else None
                        paused=profile.checkins_paused_until if profile else None
                        if (sleeping and ensure_aware(datetime.fromisoformat(sleeping))>utc_now()) or (paused and ensure_aware(paused)>utc_now()):
                            job.status='pending';job.available_at=utc_now()+timedelta(minutes=15);job.locked_at=None
                            delivery_decision(session,job,'deferred','sleeping_or_paused');session.commit();return True
                    if job.payload.get('commitment_id'):
                        commitment=session.get(Commitment,job.payload['commitment_id'])
                        if not commitment or commitment.archived_at or commitment.status!='confirmed' or commitment.revision!=job.payload.get('commitment_revision'):
                            job.status='cancelled';session.commit();return True
                if accountability_active(settings,utc_now()) and job.payload.get('routine_notification') and not any(job.payload.get(k) for k in ('accountability_slots','prayer','commitment_id')):
                    if not reserve_envelope(session,settings,job,utc_now()):
                        job.status='cancelled';job.last_error='daily_limit';job.locked_at=None;session.commit();return True
                    session.commit()
                if settings.notification_channel=='discord' and job.payload.get('routine_notification'):
                    from .services.discord_channel import send_message as discord_send
                    receipts=asyncio.run(discord_send(settings,job.payload['chat_id'],reply_text(job,settings),job.payload.get('reply_markup'),routine=True))
                else:
                    receipts=asyncio.run(send_message(settings,job.payload['chat_id'],reply_text(job,settings),job.payload['reply_markup'])) if job.payload.get('accountability_slots') else asyncio.run(send_message(settings, job.payload["chat_id"], reply_text(job,settings)))
                job.payload={**job.payload,'message_ids':receipts or [],'delivery_channel':settings.notification_channel,
                             **({'discord_dm_channel_id':settings.discord_dm_channel_id} if settings.notification_channel=='discord' else {})}
                if job.payload.get('accountability_slots'):delivered(session,settings,job,'sent')
                if job.payload.get('recall_audit_id'):
                    from .models import TelegramRecallAudit
                    audit=session.get(TelegramRecallAudit,job.payload['recall_audit_id'])
                    if audit and audit.user_id==settings.user_id:audit.status='completed'
                record_connection(session,settings.notification_channel,status='connected',success=True)
                from .models import JobRun,EncryptedEnvelope
                if job.payload.get('checkin_run_id'):
                    run=session.get(JobRun,job.payload['checkin_run_id'])
                    if run:run.status='completed';run.finished_at=utc_now()
                    from .services.scheduler_state import delivery_decision
                    delivery_decision(session,job,'completed')
                if job.payload.get('envelope_id'):
                    envelope=session.get(EncryptedEnvelope,job.payload['envelope_id'])
                    if envelope and envelope.user_id==settings.user_id:
                        envelope.status='awaiting_windows_reply_delivered'
            elif job.target == "sheets":
                if job.event_id:
                    event = session.get(Event, job.event_id)
                    if event:
                        append_event_to_sheet(session, settings, event)
            elif job.target == "calendar":
                from .services.owner_lock import lock_owner
                lock_owner(session,settings.user_id)
                commitment = session.get(Commitment, job.payload["commitment_id"])
                if commitment:session.refresh(commitment)
                removal_cancel=bool(commitment and job.job_type=='calendar_cancel'
                    and commitment.archived_at and job.payload.get('removal_revision')==commitment.revision)
                if commitment and ((commitment.archived_at and not removal_cancel) or
                    (job.job_type=='calendar_cancel' and not removal_cancel and commitment.status!='cancelled')):
                    job.status='cancelled';job.last_error='commitment_archived'
                    session.commit();return True
                if commitment:
                    if job.job_type=='calendar_cancel':
                        from .connectors.google import cancel_calendar_event
                        cancel_calendar_event(session,settings,commitment)
                    else:
                        link=upsert_calendar_event(session, settings, commitment)
                        if link and settings.telegram_allowed_user_id:
                            import base64
                            from .services.telegram_delivery import queue_private_reply
                            eid=base64.urlsafe_b64encode(f'{link.google_event_id} {link.calendar_id}'.encode()).decode().rstrip('=')
                            queue_private_reply(session,settings,'calendar-delivery:'+job.job_id,
                                'Saved in Google Calendar: '+commitment.title+'\nhttps://calendar.google.com/calendar/event?eid='+eid+
                                '\nPhone notification permission is separate from this confirmed save.',commitment.event_id)
            elif job.target == "dashboard":
                # The dashboard reads canonical data through authenticated API routes.
                pass
            elif job.target == 'obsidian':
                from .services.vault_processing import materialize_job
                from .models import CoachAction
                from .services.event_store import queue_projection
                receipt = materialize_job(session,settings,job)
                job.payload={**job.payload,'delivery_documents':[{k:r[k] for k in ('document_id','revision','cursor') if k in r} for r in receipt.get('documents',[])]}
                record_connection(session,'cloud_vault',status='healthy',success=True)
                action = session.get(CoachAction,(job.payload or {}).get('action_id')) if (job.payload or {}).get('action_id') else None
                if action:
                    action.status = 'completed'
                    queue_projection(session,event_id=None,user_id=settings.user_id,target='telegram',job_type='vault_saved',
                        payload={'chat_id':settings.telegram_allowed_user_id,'text':'Saved online in Obsidian: Telegram Saves. Your iPhone downloads it on its next successful sync.'},
                        dedupe_key='vault-saved:'+action.action_id)
            elif job.target == 'vault_index':
                from .vault_models import VaultDocument, CloudVault
                from .services.vault_processing import index_cloud_document
                doc = session.get(VaultDocument,job.payload['document_id'])
                owner = session.get(CloudVault,doc.vault_id) if doc else None
                if doc and owner and owner.user_id == settings.user_id:
                    from .services.vault_writeback import structured_writeback
                    structured_writeback(session,settings,doc)
                    index_cloud_document(session,settings,doc)
            elif job.target == 'workspace_document':
                import base64,json
                from .crypto import decrypt_secret
                from .services.conversation_history import history_key
                from .services.workspace import append_document
                from .services.telegram_delivery import queue_private_reply
                from .services.conversation_history import decrypt_history
                params=json.loads(decrypt_history(base64.b64decode(job.payload['parameters_ciphertext']),settings))
                try:
                    result=append_document(session,settings,params['resource_id'],params['revision'],params['content'])
                except Exception:
                    # Provider may have saved before a lost acknowledgement. Never
                    # append twice or silently rebase onto a changed document.
                    from .services.telegram import TelegramDeliveryUnknown
                    raise TelegramDeliveryUnknown() from None
                queue_private_reply(session,settings,'workspace-saved:'+job.job_id,result['message'])
            else:
                raise RuntimeError(f"unknown outbox target: {job.target}")
            if job.event_id:
                event = session.get(Event, job.event_id)
                if event:
                    award_for_event(session, event)
            job.status = "completed"
            job.completed_at = utc_now()
            job.last_error = None
            if recovery_action:
                from .services.worker_recovery import progress
                progress(recovery_action, job.job_id, 'completed')
            session.commit()
            return True
        except Exception as exc:
            session.rollback()
            failed = session.get(ProjectionOutbox, job.job_id)
            failure_category=type(exc).__name__
            if failed:
                if recovery_action:
                    from .services.worker_recovery import progress
                    from .models import CoachAction
                    recovery_action = session.get(CoachAction, recovery_action.action_id)
                    progress(recovery_action, failed.job_id, 'failed')
                from .services.cloud_vault import VaultError
                vault_issue=isinstance(exc,VaultError) and failed.target in ('obsidian','vault_index')
                if vault_issue:
                    record_connection(session,'cloud_vault',status='error',failure_category=exc.code,
                        manual_intervention_required=True)
                    if exc.code=='vault_storage_limit_uploads_paused':
                        from .services.event_store import queue_projection
                        queue_projection(session,event_id=None,user_id=settings.user_id,target='telegram',job_type='vault_limit_alert',
                            payload={'chat_id':settings.telegram_allowed_user_id,'text':'Vault storage limit reached. New note uploads are paused; originals and queued saves are preserved. Review storage/export options before retrying.'},
                            dedupe_key='vault-storage-alert:'+utc_now().date().isoformat())
                auth_required = _authorization_failure(exc) and failed.target in {"sheets", "calendar"}
                from .services.provider_failures import google_failure
                provider_issue=google_failure(exc) if failed.target in {'sheets','calendar'} else None
                provider_review=bool(provider_issue and provider_issue.permanent)
                conflict=isinstance(exc,CalendarConflict)
                from .services.telegram import TelegramDeliveryUnknown
                unknown=isinstance(exc,TelegramDeliveryUnknown)
                failed.status = "blocked" if auth_required or conflict or unknown or provider_review or failed.attempts>=5 else "pending"
                failed.available_at = utc_now() if auth_required else utc_now() + _backoff(failed.attempts)
                failed.last_error = "calendar_conflict" if conflict else "authorization_required" if auth_required else provider_issue.category if provider_issue else type(exc).__name__
                if provider_issue:
                    failed.payload={**failed.payload,'provider_http_status':provider_issue.http_status}
                    if provider_issue.category=='quota_limited':
                        failed.available_at=max(failed.available_at,utc_now()+timedelta(minutes=1))
                if unknown:
                    failed.last_error='delivery_unknown'
                    failed.payload={**failed.payload,'message_ids':exc.receipts}
                if failed.payload.get('accountability_slots'):
                    from .services.accountability import delivered
                    delivered(session,settings,failed,'delivery_unknown' if unknown else 'failed' if failed.status=='blocked' else 'delivery_attempted')
                if vault_issue:failed.last_error=exc.code
                failure_category=failed.last_error
                if failed.target in {'telegram_inbound','discord_inbound'}:
                    from .models import JobRun
                    run=session.get(JobRun,failed.payload.get('request_id'))
                    if run:
                        run.status='blocked' if failed.status=='blocked' else 'failed';run.finished_at=utc_now()
                        run.detail={**run.detail,'failure_category':failure_category}
                if failed.target=='telegram' and failed.payload.get('checkin_run_id'):
                    from .services.scheduler_state import delivery_decision
                    delivery_decision(session,failed,'delivery_unknown' if unknown else 'failed' if failed.status=='blocked' else 'deferred',failure_category)
                if conflict:
                    commitment=session.get(Commitment,failed.payload.get('commitment_id'))
                    if commitment:
                        commitment.status='conflict';commitment.revision+=1;commitment.updated_at=utc_now()
                integration = {"sheets": "google_sheets", "calendar": "google_calendar", "telegram": "telegram"}.get(failed.target)
                if failed.target=='telegram':integration=settings.notification_channel
                from .services.discord_channel import DiscordRateLimited
                if isinstance(exc,DiscordRateLimited):failed.available_at=max(failed.available_at,utc_now()+timedelta(seconds=exc.retry_after))
                if integration:
                    record_connection(
                        session,
                        integration,
                        status="requires_review" if conflict or provider_review and not auth_required else "requires_authorization" if auth_required else "error",
                        failure_category=failure_category,
                        manual_intervention_required=auth_required or conflict or unknown or provider_review or failed.attempts>=5,
                    )
                session.commit()
            logger.error(
                "Projection job failed: id=%s target=%s category=%s",
                job.job_id,
                job.target,
                failure_category,
            )
            return True


def maintenance_tick() -> None:
    from .services.conversation_contract import BUILD,runtime_status
    with SessionLocal() as session:
        settings = get_settings()
        if settings.worker_execution_mode != 'normal':
            from .services.worker_recovery import heartbeat
            heartbeat(session, settings)
            session.commit()
            return
        record_connection(session, "cloud_worker", status="healthy", success=True, details={"environment": settings.environment,
            'execution_mode':'normal','queue_processing_enabled':True,'maintenance_enabled':True,
            'build':BUILD,'contract_version':4,'migration_head':'0014_journal_attachments',
            'conversation_contract':runtime_status(settings),
            'conversation_diagnostics_enabled':settings.conversation_diagnostics_enabled,
            'natural_batch_confirmation_enabled':settings.telegram_natural_batch_confirmation_enabled,
            'time_policy_configured':bool(settings.calendar_day_effective_at),'anomaly_outreach_enabled':settings.proactive_anomalies_enabled})
        from .services.conversation_history import encrypt_legacy_turns
        from .services.worker_recovery import date_repairs_pending
        jobs=[('recovery',lambda:requeue_stale_jobs(session,user_id=settings.user_id,chat_id=settings.telegram_allowed_user_id,not_before=settings.worker_jobs_not_before)),
              ('legacy_turn_privacy',lambda:encrypt_legacy_turns(session,settings)),
              ('retention',lambda:process_envelope_retention(session, telegram_chat_id=settings.telegram_allowed_user_id)),
              ('registry',lambda:seed_behavioral_registry(session)),
              ('reports',lambda:None if date_repairs_pending(session,settings) else process_report_schedule(session, settings)),
              ('checkins',lambda:schedule_due_checkins(session, settings))]
        from .services.prayers import schedule as schedule_prayers
        jobs.append(('prayers',lambda:schedule_prayers(session,settings,utc_now())))
        from .services.personal_context import evaluate as evaluate_observations
        jobs.append(('observations',lambda:evaluate_observations(session,settings,utc_now())))
        if settings.conversation_diagnostics_enabled:
            from .services.conversation_diagnostics import collect_daily
            jobs.append(('conversation_diagnostics',lambda:collect_daily(session,settings)))
        if settings.cloud_vault_materialization_enabled:
            from .services.vault_processing import process_cloud_envelope
            jobs.append(('vault_envelopes',lambda:process_cloud_envelope(session,settings)))
        if settings.cloud_backup_enabled:
            from .services.cloud_backup import schedule_background_backup
            jobs.append(('cloud_backup',lambda:schedule_background_backup(settings)))
        for name,run in jobs:
            try:
                with session.begin_nested():run()
            except Exception as exc:
                if name == 'cloud_backup':
                    from .vault_models import CloudBackupRun
                    from .services.event_store import queue_projection
                    day=utc_now().date().isoformat()
                    if not session.scalar(select(CloudBackupRun).where(CloudBackupRun.backup_date==day)):
                        session.add(CloudBackupRun(backup_date=day,status='failed',failure_category=type(exc).__name__))
                    auth=_authorization_failure(exc)
                    record_connection(session,'google_drive',status='requires_authorization' if auth else 'error',
                        failure_category='authorization_required' if auth else 'backup_failed',manual_intervention_required=True)
                    queue_projection(session,event_id=None,user_id=settings.user_id,target='telegram',job_type='backup_alert',
                        payload={'chat_id':settings.telegram_allowed_user_id,'text':'Cloud backup failed. Logging and reports still work. Check Connections; Google consent may be required.'},
                        dedupe_key='cloud-backup-alert:'+day)
                logger.error('Maintenance failed: task=%s category=%s',name,type(exc).__name__)
        session.commit()


def provider_needs_consent(session, integration: str) -> bool:
    row=session.get(ConnectionStatus,integration)
    return bool(row and (row.status=='requires_authorization' or row.failure_category=='authorization_required'))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    settings.validate_for_cloud()
    if settings.environment in {"development", "test"}:
        create_schema()
    last_maintenance = 0.0
    last_sheet_reconciliation = 0.0
    last_calendar_reconciliation = 0.0
    logger.info("Ahsan OS V2 worker started")
    while True:
        if settings.worker_execution_mode != 'normal':
            now = time.monotonic()
            if now - last_maintenance >= 60:
                maintenance_tick()
                last_maintenance = now
            try:
                worked = process_one_job()
            except ValueError:
                logger.error('Recovery paused: manifest expired, changed or requires review')
                worked = False
            if not worked:
                time.sleep(1)
            continue
        worked = process_one_job()
        now = time.monotonic()
        if now - last_maintenance >= 60:
            maintenance_tick()
            last_maintenance = now
        if now - last_sheet_reconciliation >= 3600:
            try:
                with SessionLocal() as session:
                    if not provider_needs_consent(session,'google_sheets'):
                        reconcile_sheet_corrections(session, settings)
                        session.commit()
            except Exception as exc:
                with SessionLocal() as session:
                    if _authorization_failure(exc):
                        record_connection(session, "google_sheets", status="requires_authorization", failure_category="authorization_required", manual_intervention_required=True)
                        session.commit()
                logger.error("Hourly Google Sheets reconciliation failed: category=%s", "authorization_required" if _authorization_failure(exc) else type(exc).__name__)
            last_sheet_reconciliation = now
        if now - last_calendar_reconciliation >= 60:
            try:
                with SessionLocal() as session:
                    if not provider_needs_consent(session,'google_calendar'):
                        reconcile_calendar(session, settings)
                        session.commit()
            except Exception as exc:
                with SessionLocal() as session:
                    if _authorization_failure(exc):
                        record_connection(session, "google_calendar", status="requires_authorization", failure_category="authorization_required", manual_intervention_required=True)
                        session.commit()
                logger.error("Google Calendar reconciliation failed: category=%s", "authorization_required" if _authorization_failure(exc) else type(exc).__name__)
            last_calendar_reconciliation = now
        if not worked:
            time.sleep(1)


if __name__ == "__main__":
    main()
