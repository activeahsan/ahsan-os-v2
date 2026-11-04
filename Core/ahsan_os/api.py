from __future__ import annotations

import json
import hashlib
import base64
import hmac
import logging
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.exceptions import RequestValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .connectors.google import begin_oauth, finish_oauth, upload_encrypted_backup
from .crypto import read_key, seal, encrypt_secret, decrypt_secret
from .database import create_schema, get_session
from .models import (
    AnalysisRun,
    Commitment,
    ConnectionStatus,
    DailyPulse,
    EncryptedEnvelope,
    Event,
    FactorAttribution,
    Insight,
    JobRun,
    Metric,
    PostReportReflection,
    Profile,
    ProjectionOutbox,
    Regime,
    ReportPeriod,
    ReportRevision,
    SheetCorrection,
    XPLedger,
)
from .operational_time import active_timezone, policy_date_for
from .schemas import (
    AssistantQuery,
    CommandRequest,
    ContextObservationIn,
    DailyPulseIn,
    HealthIngest,
    PostReportReflectionIn,
    RegimeCreate,
    SheetCorrectionIn,
    SyncAck,
    SyncHeartbeat,
    SyncPush,
)
from .security import raw_json_body, require_bearer, secrets_match, verify_signed_body
from .services.commands import execute_system_command, _profile
from .services.actions import execute_typed_action, ActionConflict
from .services import dashboard as dashboard_projection
from .services.event_store import canonical_hash, create_event
from .schemas import EventCreate, PrivacyClass
from sqlalchemy.exc import IntegrityError
from .services.calendar_acceptance import run_calendar_acceptance
from .services.connections import record_connection, effective_connection_status
from .services.corrections import apply_sheet_correction, CorrectionConflict
from .services.records import list_events, event_evidence
from .services.costs import current_month_estimated_usd
from .services.behavioral import (
    context_load_for_date,
    decide_regime,
    propose_regime,
    record_context_observation,
    record_daily_pulse,
    run_personal_analysis,
    serialize_analysis,
    infer_abstract_context,
)
from .services.coach import _bounded_range, assistant_context, smart_coach_reply
from .services.private_memory import delete_private_document, private_memory_available, search_private_memory
from .services.health import ingest_health
from .services.pulshealth import (
    PROTOCOL_VERSIONS,
    PulsHealthBadRequest,
    PulsHealthUnsupportedVersion,
    decode_pulshealth_batch,
    ingest_pulshealth_batch,
    pulshealth_capabilities,
)
from .services.sync import acknowledge_windows_delivery, pull_for_windows, push_from_obsidian
from .services.reporting import serialize_report, serialize_revision
from .services.retention import calculate_envelope_expiry
from .services.telegram import process_telegram_update
from .settings import Settings, get_settings
from .services.envelope_delivery import seal_for_delivery


logger = logging.getLogger("ahsan_os.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_for_cloud()
    if settings.environment in {"development", "test"}:
        create_schema()
    yield


app = FastAPI(
    title="Ahsan OS Core",
    version="2.0.0a1",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

from .vault_api import router as vault_router
app.include_router(vault_router)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = str(uuid.uuid4())
    safe_path = "/webhooks/telegram/[redacted]" if request.url.path.startswith("/webhooks/telegram/") else request.url.path
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.error("Unhandled request failure id=%s category=%s", request_id, type(exc).__name__)
        response = JSONResponse(
            status_code=500,
            content={"detail": "Internal error", "request_id": request_id},
        )
    response.headers["x-request-id"] = request_id
    response.headers["cache-control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def sanitized_validation_error(request: Request, exc: RequestValidationError):
    # Pydantic error inputs can contain private narratives. Never echo them or log them.
    return JSONResponse(status_code=422, content={"detail":"Invalid request fields"})


def _require(expected: str, authorization: str | None) -> None:
    require_bearer(expected, authorization)


@app.get("/healthz")
def healthz(session: Session = Depends(get_session)):
    session.execute(text("SELECT 1"))
    return {"status": "ok", "version": app.version}


@app.get("/v1/capabilities")
def capabilities(authorization: str | None = Header(default=None),
                 x_user_id: str | None = Header(default=None, alias="X-User-ID"),
                 settings: Settings = Depends(get_settings)):
    # PulsHealth already owns this protocol path. Preserve its credential-scoped
    # response rather than registering a second shadowing FastAPI route.
    token = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
    if settings.health_ingest_secret and secrets_match(token, settings.health_ingest_secret):
        return pulshealth_server_capabilities(authorization, x_user_id, settings)
    _require(settings.core_service_secret, authorization)
    from .services.conversation_contract import BUILD,runtime_status
    return {"build": BUILD, "contract_version": 4,'notification_channel':settings.notification_channel,
            'conversation_contract':runtime_status(settings),
            "features": ["events", "evidence", "corrections", "export", "pulse", "reports", "google_authorize", "typed_actions", "archive", "restore", "bounded_assistant",
                'routine_preferences','health_capabilities','latest_sleep','source_aware_sleep','state_of_mind','xp_repair_preview','narrative_reports','encrypted_telegram_replies','xp_categories','provider_error_categories','controlled_cloud_writer_handoff','simple_commitment_completion','queued_telegram_intake','workspace_allowlist','contextual_conversation',
                'versioned_permissions','partial_pulse_updates','time_policy_v2_available','scheduler_decisions','prayer_tracking','context_explanations','anomaly_shadow','frozen_report_comparisons','commitment_archive_preview','delivery_receipts','commitment_removal'],
            "private_recall_in_dashboard": False,
            "telegram_web_search_enabled": settings.telegram_web_search_enabled,
            "conversation_diagnostics_enabled": settings.conversation_diagnostics_enabled,
            "natural_batch_confirmation_enabled": settings.telegram_natural_batch_confirmation_enabled,
            "accountability_notifications_supported": True,
            "accountability_notifications_enabled": settings.accountability_notifications_enabled,
            "accountability_effective_at": settings.accountability_effective_at}


@app.get("/v1/system/jobs")
def projection_jobs(limit: int = Query(default=50,ge=1,le=100), cursor: str | None = Query(default=None,max_length=2048),
                    include_terminal: bool = False,
                    authorization: str | None = Header(default=None),
                    session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.worker_recovery import inventory
    try:
        return inventory(session,settings,limit=limit,cursor=cursor,include_terminal=include_terminal)
    except ValueError:
        raise HTTPException(422,'Invalid or expired inventory cursor') from None


@app.get('/v1/system/recovery-manifest')
def recovery_manifest_get(job_id: list[str] = Query(min_length=1,max_length=25),
        authorization: str | None = Header(default=None), session: Session = Depends(get_session),
        settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.worker_recovery import draft
    try:
        encrypted,fingerprint,body=draft(session,settings,job_id)
        return {'encrypted_packet':base64.b64encode(encrypted).decode(),'fingerprint':fingerprint,
            'jobs':body['jobs'],'expires_at':body['expires_at'],'approved':False}
    except ValueError:
        raise HTTPException(409,'Recovery targets unavailable or changed') from None


@app.get('/v1/system/date-repair-manifest')
def date_repair_manifest_get(authorization: str | None = Header(default=None),
        session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.date_reattribution import prepare
    from .services.worker_recovery import DATE_REPAIR_TARGETS
    try:
        return {**prepare(session,settings,DATE_REPAIR_TARGETS),'approved':False,'applied':False}
    except ValueError:
        raise HTTPException(409,'Date repair needs refreshed evidence or separate dependency review') from None


@app.get('/v1/system/telegram')
async def telegram_diagnostics(authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.telegram import telegram_api
    from .services.telegram_intake import recovery_preview
    result={'queued_intake_enabled':settings.telegram_queued_intake_enabled,
        'recovery_preview':recovery_preview(session,settings),'pending_updates_discarded':False}
    replies=session.scalars(select(ProjectionOutbox).where(ProjectionOutbox.user_id==settings.user_id,
        ProjectionOutbox.target=='telegram',ProjectionOutbox.job_type=='encrypted_reply')
        .order_by(ProjectionOutbox.created_at.desc()).limit(10))
    result['contextual_conversation_enabled']=settings.telegram_contextual_conversation_enabled
    result['recent_reply_modes']=[{'delivery_job_id':r.job_id,'status':r.status,
        'reply_mode':r.payload.get('reply_mode'),'conversation_kind':r.payload.get('conversation_kind'),
        'fallback_category':r.payload.get('fallback_category')} for r in replies if r.payload.get('reply_mode')]
    try:
        info=await telegram_api(settings,'getWebhookInfo',{})
        expected=settings.public_base_url.rstrip('/')+'/webhooks/telegram/'+settings.telegram_webhook_secret
        result.update(provider_reachable=True,webhook_matches=info.get('url')==expected,
            pending_update_count=info.get('pending_update_count',0),last_error_present=bool(info.get('last_error_message')),
            last_error_at=info.get('last_error_date'))
    except Exception as exc:
        result.update(provider_reachable=False,failure_category=type(exc).__name__)
    return result


@app.get('/v1/system/conversation-diagnostics')
def conversation_diagnostic_page(cursor: str | None = Query(default=None, max_length=1024),
    limit: int = Query(default=500, ge=1, le=500),
    refresh_window: bool = False,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    if not settings.conversation_diagnostics_enabled:
        raise HTTPException(404, 'Diagnostics not enabled')
    from .services.conversation_diagnostics import collect_page
    try:
        page=collect_page(session, settings, cursor=cursor, limit=limit, refresh_window=refresh_window)
        latest=session.scalar(select(JobRun).where(JobRun.job_name=='conversation_diagnostics',
            JobRun.detail['owner'].as_string()==settings.user_id).order_by(JobRun.started_at.desc()).limit(1))
        page['collector_status']=({'status':latest.status,'at':latest.started_at.isoformat(),
            'collected':latest.detail.get('collected'),'remaining':latest.detail.get('remaining'),
            'reviewed':latest.detail.get('reviewed',0)} if latest else None)
        return page
    except ValueError:
        raise HTTPException(422, 'Invalid diagnostic cursor') from None


@app.get("/v1/events")
def events_list(cursor: str | None = Query(default=None, max_length=512), limit: int = Query(default=50, ge=1, le=100),
                date_from: date | None = None, date_to: date | None = None,
                source: str | None = Query(default=None, max_length=64),
                event_type: str | None = Query(default=None, max_length=128),
                pillar: str | None = Query(default=None, max_length=64),
                archived: bool = False,
                authorization: str | None = Header(default=None), session: Session = Depends(get_session),
                settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    try:
        return list_events(session, settings.user_id, cursor=cursor, limit=limit, date_from=date_from,
            date_to=date_to, source=source, event_type=event_type, pillar=pillar, archived=archived)
    except ValueError as exc:
        raise HTTPException(422, "Invalid history filters or cursor") from exc


@app.get("/v1/events/{event_id}")
def evidence_record(event_id: str, authorization: str | None = Header(default=None),
                    session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    try:
        return event_evidence(session, settings.user_id, event_id)
    except LookupError as exc:
        raise HTTPException(404, "Record not found") from exc


@app.post("/v1/corrections")
def dashboard_correction(payload: SheetCorrectionIn, authorization: str | None = Header(default=None),
                          session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    try:
        row, event, created = apply_sheet_correction(session, payload, settings, source="dashboard_correction")
    except CorrectionConflict as exc:
        session.rollback()
        raise HTTPException(409, "Correction ID conflicts with a previous request") from exc
    except ValueError as exc:
        session.rollback()
        raise HTTPException(422, "Target or numeric field is invalid") from exc
    if row.status == "conflict":
        session.commit()
        raise HTTPException(409, "Record changed; reload its latest revision before correcting")
    # No free-form correction reason enters the cloud ledger. Retain the user's
    # complete submission only in a Windows-key encrypted envelope.
    if created:
        ciphertext, checksum, recipient = seal_for_delivery(payload.model_dump_json().encode(), settings)
        profile = session.get(Profile, settings.user_id)
        now = datetime.now(timezone.utc)
        session.add(EncryptedEnvelope(user_id=settings.user_id, source="dashboard_correction",
            **recipient,
            source_event_id=f"{settings.user_id}:{payload.correction_id}", ciphertext=ciphertext,
            checksum=checksum, privacy_class="sensitive", status="awaiting_windows",
            expires_at=calculate_envelope_expiry(now, settings.envelope_retention_days,
                profile.vacation_until if profile else None, settings.envelope_vacation_max_days)))
    session.commit()
    return {"correction_id": row.correction_id, "status": row.status, "created": created,
            "event_id": event.event_id if event else None}


@app.post("/v1/connections/google/authorize")
def authorize_google(authorization: str | None = Header(default=None),
                     session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    url = begin_oauth(session, settings)
    session.commit()
    return {"authorization_url": url}


@app.post('/v1/connections/google/check')
def check_google_access(authorization:str|None=Header(default=None),session: Session=Depends(get_session),settings: Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .connectors.google import google_credentials
    from googleapiclient.discovery import build
    from .models import ConnectionStatus,utc_now
    results={}
    credentials=google_credentials(session,settings)
    for name in ('google_drive','google_sheets'):
        try:
            if name=='google_drive':build('drive','v3',credentials=credentials,cache_discovery=False).files().list(pageSize=1,fields='files(id)').execute()
            else:build('sheets','v4',credentials=credentials,cache_discovery=False).spreadsheets().get(spreadsheetId=settings.google_sheet_id,fields='spreadsheetId').execute()
            row=session.get(ConnectionStatus,name)
            if row:
                row.details={**(row.details or {}),'access_checked_at':utc_now().isoformat(),'access_readable':True}
                if row.failure_category in (None,'google_access_check_failed') and not row.manual_intervention_required:
                    row.status='connected';row.failure_category=None
            results[name]='readable'
        except Exception:
            results[name]='check_failed'
            row=session.get(ConnectionStatus,name)
            if row:
                row.details={**(row.details or {}),'access_checked_at':utc_now().isoformat(),'access_readable':False}
                if not row.manual_intervention_required:
                    row.status='error';row.failure_category='google_access_check_failed'
    session.commit()
    return {'results':results,'notice':'Read access only; last backup upload and projection receipts are unchanged.'}


@app.get("/v1/privacy/export")
def export_records(date_from: date, date_to: date, format: str = Query(default="json", pattern="^(json|csv)$"),
                   authorization: str | None = Header(default=None), session: Session = Depends(get_session),
                   settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    if date_to < date_from or (date_to - date_from).days > 366:
        raise HTTPException(422, "Choose a date range of no more than 366 days")
    rows, cursor = [], None
    while True:
        page = list_events(session, settings.user_id, date_from=date_from, date_to=date_to, cursor=cursor, limit=100)
        rows.extend(page["events"])
        cursor = page["next_cursor"]
        if len(rows) > 10_000:
            raise HTTPException(413, "Export exceeds 10000 records; choose a smaller date range")
        if not cursor:
            break
    from fastapi.responses import Response
    headers = {"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="ahsan-os-{date_from}-{date_to}.{format}"'}
    if format == "json":
        return JSONResponse({"version": 1, "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
            "events": rows, "local_only_narratives_included": False}, headers=headers)
    import csv
    import io
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    fields = ["event_id", "operational_date", "event_type", "source", "privacy_class", "confidence", "payload"]
    writer.writerow(fields)
    for row in rows:
        values = [json.dumps(row[k], ensure_ascii=False) if isinstance(row[k], dict) else str(row[k]) for k in fields]
        writer.writerow(["'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in values])
    return Response(output.getvalue(), media_type="text/csv", headers=headers)


@app.post("/v1/backups/upload")
async def upload_backup(
    request: Request,
    authorization: str | None = Header(default=None),
    x_backup_filename: str = Header(alias="X-Backup-Filename"),
    x_backup_tier: str = Header(alias="X-Backup-Tier"),
    x_backup_sha256: str = Header(alias="X-Backup-Sha256"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.sync_service_secret, authorization)
    expected = re.fullmatch(
        r"ahsan-os-v2-(daily|weekly|monthly)-(\d{8}T\d{6}Z)\.aosbak",
        x_backup_filename,
    )
    if not expected or expected.group(1) != x_backup_tier:
        raise HTTPException(status_code=422, detail="Invalid backup metadata")
    if not re.fullmatch(r"[0-9a-f]{64}", x_backup_sha256):
        raise HTTPException(status_code=422, detail="Invalid backup checksum")
    payload = await request.body()
    if len(payload) > 20_000_000:
        raise HTTPException(status_code=413, detail="Backup archive is too large")
    if not payload.startswith(b"AHSANOS2\x00"):
        raise HTTPException(status_code=422, detail="Invalid encrypted backup format")
    result = upload_encrypted_backup(
        session,
        settings,
        filename=x_backup_filename,
        tier=x_backup_tier,
        sha256_hex=x_backup_sha256,
        payload=payload,
    )
    session.commit()
    return result


@app.post("/webhooks/telegram/{secret}")
async def telegram_webhook(
    secret: str,
    request: Request,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    if not secrets_match(secret, settings.telegram_webhook_secret):
        raise HTTPException(status_code=404, detail="Not found")
    if settings.notification_channel!='telegram':
        raise HTTPException(status_code=410,detail='Telegram intake is retired')
    body = await raw_json_body(request)
    if settings.telegram_queued_intake_enabled:
        from .services.telegram_intake import enqueue_update
        return enqueue_update(session,settings,body)
    return await process_telegram_update(session, settings, body)


@app.post("/v1/ingest/health")
def health_ingest(
    payload: HealthIngest,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.health_ingest_secret, authorization)
    event_id, created = ingest_health(session, payload, settings)
    session.commit()
    return {"event_id": event_id, "created": created}


def pulshealth_server_capabilities(
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None, alias="X-User-ID"),
    settings: Settings = Depends(get_settings),
):
    _require(settings.health_ingest_secret, authorization)
    user_id = x_user_id or settings.pulshealth_user_id
    if user_id.lower() != settings.pulshealth_user_id.lower():
        raise HTTPException(status_code=403, detail="User ID is not authorized")
    return pulshealth_capabilities()


@app.post("/v1/batches")
async def pulshealth_batch_ingest(
    request: Request,
    authorization: str | None = Header(default=None),
    content_encoding: str | None = Header(default=None, alias="Content-Encoding"),
    x_puls_protocol: str | None = Header(default=None, alias="X-Puls-Protocol"),
    x_user_id: str | None = Header(default=None, alias="X-User-ID"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.health_ingest_secret, authorization)
    user_id = x_user_id or settings.pulshealth_user_id
    try:
        uuid.UUID(user_id)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail="X-User-ID is not a UUID") from exc
    if user_id.lower() != settings.pulshealth_user_id.lower():
        raise HTTPException(status_code=403, detail="User ID is not authorized")
    body = await request.body()
    try:
        batch = decode_pulshealth_batch(
            body,
            content_encoding=content_encoding,
            protocol_header=x_puls_protocol,
        )
    except PulsHealthUnsupportedVersion:
        return JSONResponse(
            status_code=400,
            content={"error": "unsupported protocol version", "supportedVersions": PROTOCOL_VERSIONS},
        )
    except PulsHealthBadRequest as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    try:
        result = ingest_pulshealth_batch(session, batch, settings, user_id)
    except ValueError:
        session.rollback()
        return JSONResponse(status_code=409,content={'error':'Conflicting sample identity or invalid health measurement'})
    session.commit()
    return result


@app.get('/api/apple-health/status')
def healthysync_status(authorization:str|None=Header(default=None),settings:Settings=Depends(get_settings)):
    _require(settings.healthysync_ingest_secret,authorization)
    from .services.healthysync import TYPES
    return {'receiver':'ahsan-os-core','ready':True,'schema_versions':[1,2],
        'supported_quantity_types':sorted(TYPES),'sleep':True,'workouts':True,
        'raw_waveforms_routes_and_sensitive_metadata':False,
        'cumulative_totals_require_healthkit_daily_statistics':True}

@app.post('/api/apple-health/sync')
async def healthysync_ingest(request:Request,authorization:str|None=Header(default=None),
    x_device_id:str|None=Header(default=None,alias='X-Device-Id'),
    session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.healthysync_ingest_secret,authorization)
    from .services.healthysync import ingest
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>8*1024*1024:raise HTTPException(413,'Health batch too large')
    try:
        from starlette.concurrency import run_in_threadpool
        def persist():
            import time
            started=time.monotonic()
            result=ingest(session,settings,json.loads(body),x_device_id)
            row=session.get(ConnectionStatus,'healthysync')
            if row:row.details={**(row.details or {}),'processing_ms':round((time.monotonic()-started)*1000)}
            session.commit()
            return result
        # Large retained backfills perform synchronous SQL/encryption. Do not
        # block the API event loop (dashboard/phone health checks) while they run.
        return await run_in_threadpool(persist)
    except PermissionError:
        session.rollback();raise HTTPException(403,'Device not paired or health ingestion disabled') from None
    except (ValueError,TypeError,KeyError):
        session.rollback();raise HTTPException(409,'Invalid, conflicting or unsupported health batch; no partial save') from None


@app.post("/v1/ingest/sheets-correction")
async def sheets_correction(
    request: Request,
    x_ahsan_timestamp: str | None = Header(default=None),
    x_ahsan_signature: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    body = await raw_json_body(request)
    verify_signed_body(body, settings.sheets_webhook_secret, x_ahsan_timestamp, x_ahsan_signature)
    try:
        payload = SheetCorrectionIn.model_validate_json(body)
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Invalid correction") from exc
    row, event, created = apply_sheet_correction(session, payload, settings)
    session.commit()
    return {"status": row.status, "event_id": event.event_id if event else None, "created": created, "error": row.error}


@app.get("/v1/sync/pull")
def sync_pull(
    authorization: str | None = Header(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.sync_service_secret, authorization)
    result = pull_for_windows(session, limit, settings=settings)
    record_connection(session, "obsidian", status="connected", success=True, details={"worker": settings.windows_worker_id})
    session.commit()
    return result


@app.post("/v1/sync/ack")
def sync_ack(
    payload: SyncAck,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.sync_service_secret, authorization)
    result = acknowledge_windows_delivery(session, payload, settings=settings)
    record_connection(session, "obsidian", status="connected", success=True, details={"worker": payload.worker_id})
    session.commit()
    return result


@app.post("/v1/sync/push")
def sync_push(
    payload: SyncPush,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.sync_service_secret, authorization)
    if settings.cloud_vault_materialization_enabled:
        raise HTTPException(409,'Cloud vault is the active writer; use the Obsidian connector')
    result = push_from_obsidian(session, payload, settings)
    record_connection(session, "obsidian", status="connected", success=True, details={"worker": payload.worker_id})
    session.commit()
    return result


@app.post("/v1/sync/heartbeat")
def sync_heartbeat(
    payload: SyncHeartbeat,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.sync_service_secret, authorization)
    record_connection(
        session,
        "windows_worker",
        status="healthy" if payload.status == "healthy" else payload.status,
        success=payload.status == "healthy",
        details={"worker": payload.worker_id, **({"vault_revision": payload.vault_revision} if payload.vault_revision else {})},
    )
    session.commit()
    return {"status": "ok", "worker_id": payload.worker_id}


@app.post("/v1/commands")
def commands(
    payload: CommandRequest,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    receipt = None
    if bool(payload.command) == bool(payload.operation):
        raise HTTPException(422, 'Choose either a command or a typed operation')
    if payload.operation and (not payload.source_event_id or not payload.confirmed):
        raise HTTPException(422, 'Confirmed actions require a submission ID')
    fingerprint = canonical_hash(payload.model_dump(mode='json', exclude={'source_event_id'}))
    if payload.source_event_id:
        # Serialize commands per owner on PostgreSQL. The unique event key is the
        # final protection; reserve it before doing any projection mutations.
        from .services.owner_lock import lock_owner
        lock_owner(session,settings.user_id)
        receipt = session.scalar(select(Event).where(Event.source == "dashboard_command",
            Event.source_event_id == f"{settings.user_id}:{payload.source_event_id}"))
        if receipt:
            if receipt.payload.get("request_hash") != fingerprint:
                raise HTTPException(status_code=409, detail="Submission ID already used for a different command")
            return receipt.payload["result"]
        clock = dashboard_projection.clock_metadata(session, settings)
        try:
            receipt, _ = create_event(session, EventCreate(source="dashboard_command",
                source_event_id=f"{settings.user_id}:{payload.source_event_id}", event_type="system.command",
                occurred_at_utc=datetime.now(timezone.utc), source_timezone=clock["timezone"],
                operational_timezone=clock["timezone"], privacy_class=PrivacyClass.NON_SENSITIVE,
                payload={"request_hash": fingerprint}, confidence=1), settings)
        except IntegrityError:
            session.rollback()
            receipt = session.scalar(select(Event).where(Event.source == "dashboard_command",
                Event.source_event_id == f"{settings.user_id}:{payload.source_event_id}"))
            if receipt and receipt.payload.get("request_hash") == fingerprint:
                return receipt.payload["result"]
            raise HTTPException(status_code=409, detail="Submission conflict")
    try:
        result = execute_typed_action(session, settings, payload.operation, payload.parameters, payload.source_event_id, payload.confirmed) if payload.operation else execute_system_command(session, payload.command, settings, source_event_id=payload.source_event_id)
    except ActionConflict:
        session.rollback()
        raise HTTPException(status_code=409, detail='Record revision or calendar slot conflict')
    except ValueError:
        session.rollback()
        raise HTTPException(status_code=422, detail="Command parameters are invalid")
    if result is None:
        session.rollback()
        raise HTTPException(status_code=422, detail="Command requires conversational interpretation")
    if receipt:
        receipt.payload = {"request_hash": fingerprint, "result": result}
    session.commit()
    return result


@app.get('/v1/commitments/removed')
def removed_commitments(authorization: str | None=Header(default=None),
        session: Session=Depends(get_session),settings: Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.permissions import require
    from .services.commitment_removal import removed_records
    require(session,settings,'read_records')
    return {'commitments':removed_records(session,settings)}


from .schemas import PublicWebRequest

@app.post('/v1/public-web/search')
def public_web_search(payload: PublicWebRequest,authorization: str | None=Header(default=None),
        session: Session=Depends(get_session),settings: Settings=Depends(get_settings)):
    """Explicit owner/service public lookup; never a side-effecting health GET."""
    _require(settings.core_service_secret,authorization)
    from .services.permissions import require
    from .services.public_web import search
    require(session,settings,'read_records')
    return search(session,settings,{'query':payload.topic},question=payload.topic)


@app.post("/v1/check-ins/daily-pulse")
def daily_pulse(
    payload: DailyPulseIn,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    session.execute(select(Profile).where(Profile.user_id == settings.user_id).with_for_update()).first()
    try:
        row, created = record_daily_pulse(session, payload, settings)
    except IntegrityError:
        session.rollback()
        try:
            row, created = record_daily_pulse(session, payload, settings)
        except ValueError:
            raise HTTPException(status_code=409, detail='Submission conflict')
    except ValueError:
        raise HTTPException(status_code=409, detail='Submission conflict')
    session.commit()
    return {
        "pulse_id": row.pulse_id,
        "operational_date": row.operational_date.isoformat(),
        "created": created,
        "revision": (row.submission_meta or {}).get('revision', 1),
    }


@app.get("/v1/gamification")
def gamification(authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    return dashboard_projection.gamification(session, settings)


@app.get('/v1/health/capabilities')
def health_capabilities(authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.health_status import health_status
    return health_status(session, settings)


@app.post('/v1/gamification/repair/preview')
def xp_preview(authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.xp_repair import preview_repair
    result=preview_repair(session,settings);session.commit();return result


@app.post('/v1/gamification/repair/confirm')
def xp_confirm(payload:dict,authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.xp_repair import confirm_repair
    try:
        if set(payload)!={'preview_id','input_hash','event_ids','confirmed'} or payload['confirmed'] is not True:
            raise ValueError('Explicit confirmation is required')
        result=confirm_repair(session,settings,payload['preview_id'],payload['event_ids'],payload['input_hash'])
        session.commit();return result
    except (ValueError,TypeError,KeyError):
        session.rollback();raise HTTPException(409,'Repair preview expired, changed or not confirmed')


@app.get('/v1/routine')
def routine_get(authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.routine import routine_preferences
    profile = session.get(Profile, settings.user_id)
    return {'preferences': routine_preferences(session, settings), 'revision': profile.revision if profile else 1}


@app.get('/v1/time-policy')
def time_policy_get(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .time_policy import rollout_preview,activation,version_at
    return {'current_version':version_at(datetime.now(timezone.utc),settings),
        'configured_effective_at':activation(settings).isoformat() if activation(settings) else None,
        'preview':rollout_preview(settings,datetime.now(timezone.utc))}


@app.get('/v1/prayers')
def prayers_get(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.prayers import preferences,history,preferences_payload
    p=preferences(session,settings)
    return {'preferences':preferences_payload(p),'history':history(session,settings),
        'reminder_status':'configured' if p.reminders else 'disabled_needs_preferences',
        'scoring':'No prayer XP or religious score. Unlogged remains unknown.'}


@app.put('/v1/prayers/preferences')
def prayers_preferences_put(payload:dict,authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.prayers import save_preferences
    try:
        if set(payload)!={'preferences','expected_version','confirmed'} or payload['confirmed'] is not True:raise ValueError()
        result=save_preferences(session,settings,payload['preferences'],payload['expected_version']);session.commit()
        return {'preferences':result}
    except (ValueError,TypeError):session.rollback();raise HTTPException(409,'Prayer preferences invalid or changed; reload')


@app.post('/v1/prayers/timings/preview')
def prayers_timings_preview(payload:dict,authorization:str|None=Header(default=None),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.prayers import preview_timings
    try:
        if set(payload)!={'preferences'}:raise ValueError()
        return preview_timings(payload['preferences'])
    except (ValueError,TypeError):raise HTTPException(422,'Choose a valid location, timezone, method and Asr convention')


@app.post('/v1/prayers/record')
def prayers_record_post(payload:dict,authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.prayers import record
    try:
        if not {'name','state','on','source_id'}<=set(payload) or set(payload)-{'name','state','on','source_id','expected_revision'}:raise ValueError()
        if not isinstance(payload['source_id'],str) or not 1<=len(payload['source_id'])<=128:raise ValueError()
        result=record(session,settings,**payload);session.commit();return result
    except (ValueError,TypeError,AttributeError):session.rollback();raise HTTPException(409,'Prayer entry invalid or changed; your draft is retained')


@app.get('/v1/delivery/{job_id}')
def delivery_get(job_id:str,authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.delivery_receipts import delivery_receipt
    try:return delivery_receipt(session,settings,job_id)
    except ValueError:raise HTTPException(404,'Delivery receipt unavailable')


@app.post('/v1/journal-attachments/{identity}/content')
async def journal_attachment_upload(identity:str,request:Request,authorization:str|None=Header(default=None),
        x_upload_token:str=Header(default=''),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.journal_attachments import upload,MAX_BYTES
    from .services.cloud_vault import VaultError
    if len(x_upload_token)>200:raise HTTPException(400,'Invalid upload token')
    try:
        import asyncio
        parts=[];size=0
        async with asyncio.timeout(20):
            async for part in request.stream():
                size+=len(part)
                if size>MAX_BYTES:raise HTTPException(413,'Photo is too large')
                parts.append(part)
        result=upload(session,settings,identity,x_upload_token,b''.join(parts))
        session.commit();return result
    except TimeoutError:
        session.rollback();raise HTTPException(408,'Upload expired; inspect the existing attachment receipt before retrying')
    except VaultError as exc:
        session.rollback();raise HTTPException(exc.status,exc.code)
    except ValueError:
        session.rollback();raise HTTPException(409,'Photo or approval unavailable, changed or expired')


@app.get('/v1/journal-attachments/{identity}/content')
def journal_attachment_download(identity:str,authorization:str|None=Header(default=None),
        session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.journal_attachments import download
    try:data,p=download(session,settings,identity)
    except ValueError:raise HTTPException(404,'Photo unavailable')
    from fastapi.responses import Response
    return Response(data,media_type=p['media_type'],headers={'Content-Disposition':'attachment; filename="photo.'+p['media_type'].split('/')[1]+'"',
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})


@app.post('/v1/chatgpt/{operation}')
async def chatgpt_connector(operation:str,request:Request,authorization:str|None=Header(default=None),
        session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    if not settings.chatgpt_connector_enabled:raise HTTPException(404,'Connector disabled')
    from .services import chatgpt_gateway as gateway
    from .services.cloud_vault import VaultError
    from .services.connector_errors import ConnectorError,detail as failure_detail
    from pydantic import ValidationError
    from sqlalchemy.exc import SQLAlchemyError
    payload={};commit_started=False
    try:
        body=await raw_json_body(request)
        if len(body)>100000:raise HTTPException(413,'Connector request too large')
        payload=json.loads(body)
        if not isinstance(payload,dict):raise ValueError()
        if operation=='read':
            if set(payload)!={'name','arguments'} or not isinstance(payload['arguments'],dict):raise ValueError()
            result=gateway.read(session,settings,payload['name'],payload['arguments'])
        elif operation=='preview':result=gateway.prepare(session,settings,payload)
        elif operation=='confirm':
            if set(payload)!={'action_id','fingerprint'}:raise ValueError()
            result=gateway.confirm(session,settings,payload['action_id'],payload['fingerprint'])
        elif operation=='cancel':
            if set(payload)!={'action_id','fingerprint'}:raise ValueError()
            from .services.owner_lock import lock_owner
            lock_owner(session,settings.user_id)
            result=gateway.receipt(session,settings,payload['action_id'])
            if result['fingerprint']!=payload['fingerprint'] or result['state']!='proposed':raise ValueError()
            from .models import CoachAction
            row=session.get(CoachAction,payload['action_id']);row.status='cancelled'
            result=gateway.receipt(session,settings,row.action_id)
        else:raise HTTPException(404,'Unknown connector operation')
        if len(json.dumps(result,default=str).encode())>250000:raise ValueError()
        commit_started=True
        session.commit()
        commit_started=False
        return result
    except HTTPException:
        session.rollback()
        raise
    except Exception as exc:
        session.rollback()
        stage=operation if operation in {'read','preview','confirm','cancel'} else 'unknown'
        code='internal_error';status=500;extra={}
        if isinstance(exc,ConnectorError):code,stage,status=exc.code,exc.stage,409
        elif isinstance(exc,ValidationError):code,status='validation_failed',422
        elif isinstance(exc,VaultError):
            code,status='storage_rejected',exc.status
            if exc.code in {'vault_storage_limit_uploads_paused','note_size_limit','credential_content_not_synced','cloud_vault_disabled','document_not_found'}:extra['storage_code']=exc.code
        elif isinstance(exc,SQLAlchemyError):code='database_failure'
        elif isinstance(exc,(ValueError,TypeError)):code,status='request_rejected',409
        if commit_started:code,status='outcome_uncertain',503;extra['transaction_state']='uncertain'
        identity=payload.get('action_id') if isinstance(payload,dict) else None
        if not isinstance(identity,str) or not re.fullmatch(r'[a-f0-9-]{36}',identity):identity='not_provided'
        logger.warning('chatgpt_connector_rejected operation=%s action_id=%s stage=%s code=%s exception=%s',
            operation if operation in {'read','preview','confirm','cancel'} else 'unknown',identity,stage,code,type(exc).__name__)
        raise HTTPException(status,failure_detail(code,stage,**extra)) from None


@app.post('/v1/prayers/snooze')
def prayers_snooze_post(payload:dict,authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.prayers import snooze
    try:
        if set(payload)!={'name','minutes','source_id'} or not isinstance(payload['source_id'],str) or not 1<=len(payload['source_id'])<=128:raise ValueError()
        result=snooze(session,settings,**payload);session.commit();return result
    except (ValueError,TypeError):session.rollback();raise HTTPException(409,'Snooze requires an enabled prayer and a valid interval')


@app.get('/v1/scheduler/decisions')
def scheduler_decisions_get(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.scheduler_state import diagnostics
    return {'decisions':diagnostics(session,settings)}


@app.get('/v1/observations')
def observations_get(authorization: str | None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    rows=list(session.scalars(select(Event).where(Event.user_id==settings.user_id,Event.event_type=='observation.anomaly_candidate')
        .order_by(Event.created_at.desc()).limit(20)))
    profile=session.get(Profile,settings.user_id)
    return {'observations':[{'id':row.event_id,**row.payload} for row in rows],
        'shadow_started_at':(profile.profile_data or {}).get('anomaly_shadow_started_at') if profile else None,
        'outreach_enabled':settings.proactive_anomalies_enabled,
        'explanation_count':session.scalar(select(func.count()).select_from(Event).where(Event.user_id==settings.user_id,Event.event_type=='context.statement')) or 0,
        'limitations':'Descriptive engineering thresholds, not clinical scores or proven personal causes. Missing evidence stays unknown.'}


@app.get('/v1/assistant/permissions')
def permissions_get(authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.permissions import policy
    return {'permissions': policy(session,settings).model_dump()}


@app.put('/v1/assistant/permissions')
def permissions_put(payload: dict, authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.permissions import save_policy
    try:
        if set(payload) != {'permissions','expected_version'} or type(payload['expected_version']) is not int:
            raise ValueError('Invalid permission update')
        result = save_policy(session,settings,payload['permissions'],payload['expected_version'])
        session.commit()
        return {'permissions': result}
    except ValueError:
        session.rollback()
        raise HTTPException(409,'Permissions changed or invalid; reload before saving')


@app.put('/v1/routine')
def routine_put(payload: dict, authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    from .services.routine import save_routine
    try:
        if set(payload) != {'preferences','revision'}:
            raise ValueError('Invalid routine request')
        result = save_routine(session,settings,payload['preferences'],payload['revision'])
        session.commit()
        return result
    except ValueError:
        session.rollback()
        raise HTTPException(409,'Routine changed or invalid; reload before saving')


@app.get("/v1/check-ins/daily-pulse/history")
def pulse_history(days: int = Query(default=7), authorization: str | None = Header(default=None), session: Session = Depends(get_session), settings: Settings = Depends(get_settings)):
    _require(settings.core_service_secret, authorization)
    if days not in {7, 30, 90}:
        raise HTTPException(status_code=422, detail="History window must be 7, 30, or 90 days")
    return dashboard_projection.pulse_history(session, settings, days)


@app.post("/v1/regimes")
def create_regime(
    payload: RegimeCreate,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    row = propose_regime(session, payload, settings)
    session.commit()
    return {"regime_id": row.regime_id, "status": row.status}


def _regime_decision(
    regime_id: str,
    approved: bool,
    authorization: str | None,
    session: Session,
    settings: Settings,
):
    _require(settings.core_service_secret, authorization)
    try:
        row = decide_regime(session, regime_id, approved, settings)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session.commit()
    return {"regime_id": row.regime_id, "status": row.status, "revision": row.revision}


@app.post("/v1/regimes/{regime_id}/confirm")
def confirm_regime(
    regime_id: str,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    return _regime_decision(regime_id, True, authorization, session, settings)


@app.post("/v1/regimes/{regime_id}/reject")
def reject_regime(
    regime_id: str,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    return _regime_decision(regime_id, False, authorization, session, settings)


@app.get("/v1/reports")
def list_reports(
    authorization: str | None = Header(default=None),
    limit: int = Query(default=24, ge=1, le=100),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    rows = list(
        session.scalars(
            select(ReportPeriod)
            .where(ReportPeriod.user_id == settings.user_id)
            .order_by(ReportPeriod.period_end.desc())
            .limit(limit)
        )
    )
    return {"reports": [serialize_report(session, row) for row in rows]}


def _owned_report(session: Session, settings: Settings, report_id: str) -> ReportPeriod:
    row = session.get(ReportPeriod, report_id)
    if row is None or row.user_id != settings.user_id:
        raise HTTPException(status_code=404, detail="Report not found")
    return row


@app.get("/v1/reports/{report_id}")
def get_report(
    report_id: str,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    return serialize_report(session, _owned_report(session, settings, report_id))


@app.get("/v1/reports/{report_id}/revisions")
def get_report_revisions(
    report_id: str,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    report = _owned_report(session, settings, report_id)
    rows = list(
        session.scalars(
            select(ReportRevision)
            .where(ReportRevision.report_id == report.report_id)
            .order_by(ReportRevision.revision_number.desc())
        )
    )
    return {"revisions": [serialize_revision(row) for row in rows]}


@app.post("/v1/reports/{report_id}/reflection")
def create_report_reflection(
    report_id: str,
    payload: PostReportReflectionIn,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    report = _owned_report(session, settings, report_id)
    existing = session.scalar(
        select(PostReportReflection).where(
            PostReportReflection.user_id == settings.user_id,
            PostReportReflection.source_event_id == payload.source_event_id,
        )
    )
    if existing:
        return {"reflection_id": existing.reflection_id, "created": False}
    occurred = payload.occurred_at.astimezone(timezone.utc)
    profile = session.get(Profile, settings.user_id)
    timezone_name = active_timezone(
        profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,
        profile.travel_until if profile else None,
        occurred,
    )
    row = PostReportReflection(
        user_id=settings.user_id,
        referenced_report_id=report.report_id,
        source_event_id=payload.source_event_id,
        operational_date=policy_date_for(occurred, timezone_name, settings),
        answers=[
            {
                "question_id": item.question_id,
                "answered": True,
                "length_bucket": "short" if len(item.answer) < 200 else "medium" if len(item.answer) < 800 else "long",
            }
            for item in payload.answers
        ],
        abstract_context=[item.model_dump(mode="json") for item in payload.abstract_context],
    )
    session.add(row)
    session.flush()
    raw_reflection = json.dumps(
        {
            "post_report_reflection": {
                "report_id": report.report_id,
                "period_start": report.period_start.isoformat(),
                "period_end": report.period_end.isoformat(),
                "occurred_at": occurred.isoformat(),
                "answers": [item.model_dump() for item in payload.answers],
            }
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    ciphertext, checksum, recipient = seal_for_delivery(raw_reflection, settings)
    envelope = EncryptedEnvelope(
        **recipient,
        user_id=settings.user_id,
        source="dashboard_reflection",
        source_event_id=payload.source_event_id,
        ciphertext=ciphertext,
        checksum=checksum,
        privacy_class="sensitive",
        status="awaiting_windows",
        expires_at=calculate_envelope_expiry(
            datetime.now(timezone.utc),
            settings.envelope_retention_days,
            profile.vacation_until if profile else None,
            settings.envelope_vacation_max_days,
        ),
    )
    session.add(envelope)
    for item in payload.abstract_context:
        record_context_observation(session, item, settings)
    for answer_index, answer in enumerate(payload.answers):
        answer_hash = hashlib.sha256(answer.answer.encode("utf-8")).hexdigest()
        for factor in infer_abstract_context(answer.answer):
            record_context_observation(
                session,
                ContextObservationIn(
                    factor_key=factor,
                    intensity="unknown",
                    occurred_at=occurred,
                    source="system",
                    source_reference=f"{payload.source_event_id}:answer:{answer_index}:{factor}",
                    evidence_hash=answer_hash,
                    confidence=0.8,
                ),
                settings,
            )
    session.commit()
    return {"reflection_id": row.reflection_id, "created": True, "operational_date": row.operational_date.isoformat()}


@app.get("/v1/insights/explanations")
def insight_explanations(
    outcome_key: str = Query(default="calls", min_length=1, max_length=128),
    refresh: bool = Query(default=False),
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    run = None
    if not refresh:
        run = session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.user_id == settings.user_id, AnalysisRun.outcome_key == outcome_key)
            .order_by(AnalysisRun.created_at.desc())
            .limit(1)
        )
    if run is None:
        run = run_personal_analysis(session, settings, outcome_key)
        session.commit()
    return serialize_analysis(session, run)


@app.get("/v1/insights/explanations/{attribution_id}/evidence")
def insight_explanation_evidence(
    attribution_id: str,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    row = session.get(FactorAttribution, attribution_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Explanation not found")
    run = session.get(AnalysisRun, row.analysis_id)
    if run is None or run.user_id != settings.user_id:
        raise HTTPException(status_code=404, detail="Explanation not found")
    return {
        "factor_key": row.factor_key,
        "supporting_event_ids": row.evidence_event_ids,
        "counterevidence_event_ids": row.counterevidence_event_ids,
        "confidence": float(row.confidence),
        "coverage": float(row.coverage),
        "model_version": run.model_version,
        "validation": run.validation,
    }


@app.post("/v1/assistant/query")
def assistant_query(
    payload: AssistantQuery,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    # Telegram recall calls the service directly after validating its sender and
    # explicit phrase. This browser-facing endpoint can never grant that mode.
    if payload.channel != "dashboard" or payload.private_recall or payload.requested_scope != "safe":
        raise HTTPException(403, "Dashboard assistant permits dashboard-safe scope only")
    fingerprint = canonical_hash(payload.model_dump(mode="json"))
    receipt = None
    if payload.source_event_id:
        _profile(session, settings)
        session.execute(select(Profile).where(Profile.user_id == settings.user_id).with_for_update()).first()
        receipt = session.scalar(select(JobRun).where(JobRun.job_name == "assistant_receipt",
            JobRun.detail["owner"].as_string() == settings.user_id,
            JobRun.detail["submission_id"].as_string() == payload.source_event_id))
        if receipt:
            if receipt.detail.get("fingerprint") != fingerprint:
                raise HTTPException(409, "Submission ID already used for a different question")
            from .services.conversation_history import decrypt_history
            try:
                return json.loads(decrypt_history(base64.b64decode(receipt.detail['response_ciphertext']),settings,purpose='assistant_receipt'))
            except Exception:
                raise HTTPException(503, 'Saved reply is unavailable after credential rotation; it was not regenerated or charged again')
    context = assistant_context(session, payload, settings)
    reply = smart_coach_reply(session, payload, context, settings)
    # Private excerpts are server-side model context only.  A dashboard client
    # receives provenance metadata and the answer, never the raw note body.
    public_context = {key: value for key, value in context.items() if key != "private_evidence"}
    result = {
        "reply": reply,
        "tools_used": public_context.get("tools_used", []),
        "evidence": public_context.get("data", {}).get("recent_events", []),
        "coverage": public_context.get("coverage"),
        "freshness": public_context.get("freshness"),
        "private_context_used": public_context.get("private_context_used", False),
        "requires_confirmation": False,
        "suggested_command": None,
        "safety_event": public_context.get("safety_event", False),
        **public_context,
    }
    if payload.source_event_id:
        from .services.conversation_history import encrypt_history
        encrypted_reply=base64.b64encode(encrypt_history(json.dumps(result,default=str).encode(),settings,purpose='assistant_receipt')).decode()
        session.add(JobRun(job_name="assistant_receipt", status="completed", finished_at=datetime.now(timezone.utc),
            detail={"owner": settings.user_id, "submission_id": payload.source_event_id,
                    "fingerprint": fingerprint, "response_ciphertext": encrypted_reply, "cache_key_version":1}))
    # Includes usage flushed by the provider even when the answer falls back.
    session.commit()
    return result


@app.post("/v1/private-memory/search")
def private_memory_search(
    payload: AssistantQuery,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    if not payload.private_recall:
        raise HTTPException(status_code=403, detail="Explicit private_recall is required")
    if not private_memory_available(settings):
        raise HTTPException(status_code=503, detail="Private recall is not configured")
    start, end = _bounded_range(payload, date.fromisoformat(dashboard_projection.clock_metadata(session, settings)["operational_date"]))
    result = search_private_memory(session, settings, query=payload.message, date_from=start, date_to=end)
    # This endpoint is intended for internal server callers and returns only
    # bounded excerpts; ordinary dashboard assistant responses use the safer
    # metadata-only contract above.
    return {"private_context_used": bool(result.get("results")), **result}


@app.delete("/v1/private-memory/{document_id}")
def private_memory_delete(
    document_id: str,
    confirm: bool = Query(default=False),
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    if not confirm:
        raise HTTPException(status_code=409, detail="Explicit confirmation is required")
    deleted = delete_private_document(session, settings, document_id)
    session.commit()
    return {"deleted": deleted, "document_id": document_id, "receipt": hashlib.sha256(document_id.encode()).hexdigest()}


@app.post("/v1/diagnostics/calendar-acceptance")
def calendar_acceptance(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    return run_calendar_acceptance(session, settings)


def _serialize_event(item: Event) -> dict[str, Any]:
    return {
        "event_id": item.event_id,
        "source_event_id": item.source_event_id,
        "event_type": item.event_type,
        "source": item.source,
        "occurred_at_utc": None if item.payload.get('occurrence_precision')=='date' else item.occurred_at_utc.isoformat(),
        "occurrence_precision": item.payload.get('occurrence_precision','instant'),
        "occurred_on": item.payload.get('occurrence_date'),
        "source_timezone": item.source_timezone,
        "operational_timezone": item.operational_timezone,
        "operational_date": item.operational_date.isoformat(),
        "received_at": item.received_at.isoformat(),
        "privacy_class": item.privacy_class,
        "payload": {k:v for k,v in item.payload.items() if not k.endswith('_ciphertext')},
        "confidence": float(item.confidence),
        "schema_version": item.schema_version,
        "supersedes_event_id": item.supersedes_event_id,
        "created_at": item.created_at.isoformat(),
    }


def _dashboard_view(session: Session, settings: Settings, view: str) -> dict[str, Any]:
    if view == 'finance':return dashboard_projection.clock_metadata(session,settings)
    if view == 'pillars':
        return dashboard_projection.pillar_data(session, settings)
    if view == "today":
        return dashboard_projection.today_data(session, settings)
    if view == "trends":
        return dashboard_projection.trends(session, settings)
    if view == "calendar":
        return {**dashboard_projection.clock_metadata(session, settings), "commitments": dashboard_projection.commitment_records(session, settings)}
    profile = session.get(Profile, settings.user_id)
    timezone_name = active_timezone(
        profile.operational_timezone if profile else settings.operational_timezone,
        profile.travel_timezone if profile else None,
        profile.travel_until if profile else None,
    )
    today = policy_date_for(datetime.now(timezone.utc), timezone_name, settings)
    if view == "today":
        metrics = list(session.scalars(select(Metric).where(Metric.operational_date == today)))
        pulse = session.scalar(
            select(DailyPulse)
            .where(DailyPulse.user_id == settings.user_id, DailyPulse.operational_date == today)
            .order_by(DailyPulse.occurred_at_utc.desc())
            .limit(1)
        )
        commitments = list(
            session.scalars(
                select(Commitment).where(Commitment.status.in_(["proposed", "confirmed", "in_progress"]))
            )
        )
        return {
            "operational_date": today.isoformat(),
            "timezone": timezone_name,
            "metrics": [
                {
                    "name": item.metric_name,
                    "value": float(item.value_number) if item.value_number is not None else item.value_text,
                    "unit": item.unit,
                    "source": item.source,
                    "confidence": float(item.confidence),
                }
                for item in metrics
            ],
            "commitments": [
                {
                    "id": item.commitment_id,
                    "title": item.title,
                    "pillar": item.pillar,
                    "status": item.status,
                    "scheduled_start": item.scheduled_start_utc.isoformat() if item.scheduled_start_utc else None,
                }
                for item in commitments
            ],
            "daily_pulse": (
                {
                    "mood": pulse.mood,
                    "energy": pulse.energy,
                    "stress": pulse.stress,
                    "context_tag": pulse.context_tag,
                    "timing": pulse.timing,
                }
                if pulse else None
            ),
            "context_load": context_load_for_date(session, settings, today),
        }
    if view == "pillars":
        cutoff = today - timedelta(days=29)
        events = list(session.scalars(select(Event).where(Event.user_id == settings.user_id, Event.operational_date.between(cutoff, today))))
        counts: dict[str, int] = {}
        for event in events:
            pillar = str(event.payload.get("pillar") or event.event_type.split(".", 1)[0])
            if pillar == "study":
                pillar = "ca"
            counts[pillar] = counts.get(pillar, 0) + 1
        return {"window_days": 30, "event_counts": counts, "coverage_days": len({e.operational_date for e in events})}
    if view == "trends":
        cutoff = today - timedelta(days=30)
        metrics = list(session.scalars(select(Metric).where(Metric.operational_date >= cutoff).order_by(Metric.operational_date)))
        return {
            "series": [
                {
                    "date": item.operational_date.isoformat(),
                    "name": item.metric_name,
                    "value": float(item.value_number) if item.value_number is not None else item.value_text,
                    "unit": item.unit,
                    "source": item.source,
                }
                for item in metrics
            ],
            "coverage_days": len({m.operational_date for m in metrics}),
        }
    if view == "calendar":
        commitments = list(session.scalars(select(Commitment).order_by(Commitment.scheduled_start_utc).limit(100)))
        return {"commitments": [{"id": c.commitment_id, "title": c.title, "status": c.status, "start": c.scheduled_start_utc.isoformat() if c.scheduled_start_utc else None, "end": c.scheduled_end_utc.isoformat() if c.scheduled_end_utc else None} for c in commitments]}
    if view == "insights":
        from .services.dashboard_brief import evidence_brief
        rows = dashboard_projection.owned_insights(session, settings)
        analyses = list(
            session.scalars(
                select(AnalysisRun)
                .where(AnalysisRun.user_id == settings.user_id)
                .order_by(AnalysisRun.created_at.desc())
                .limit(10)
            )
        )
        return {
            "insights": [{"id": i.insight_id, "hypothesis": i.hypothesis, "supporting_event_ids": i.supporting_event_ids, "counterevidence_event_ids": i.counterevidence_event_ids, "confidence": float(i.confidence), "matched_days": i.matched_days, "missing_data_coverage": float(i.missing_data_coverage), "status": i.status} for i in rows],
            "analyses": [serialize_analysis(session, item) for item in analyses],
            "evidence_brief":evidence_brief(session,settings),
        }
    if view == "coach":
        from .services.dashboard_brief import evidence_brief
        reports = list(
            session.scalars(
                select(ReportPeriod)
                .where(ReportPeriod.user_id == settings.user_id)
                .order_by(ReportPeriod.period_end.desc())
                .limit(12)
            )
        )
        regimes = list(
            session.scalars(
                select(Regime)
                .where(Regime.user_id == settings.user_id)
                .order_by(Regime.start_date.desc())
                .limit(20)
            )
        )
        analyses = list(
            session.scalars(
                select(AnalysisRun)
                .where(AnalysisRun.user_id == settings.user_id)
                .order_by(AnalysisRun.created_at.desc())
                .limit(10)
            )
        )
        return {
            "reports": [serialize_report(session, item) for item in reports],
            "regimes": [
                {
                    "id": item.regime_id,
                    "type": item.regime_type,
                    "start_date": item.start_date.isoformat(),
                    "end_date": item.end_date.isoformat() if item.end_date else None,
                    "status": item.status,
                    "explanation": item.explanation,
                    "comparison_effect": item.comparison_effect,
                }
                for item in regimes
            ],
            "analyses": [serialize_analysis(session, item) for item in analyses],
            "evidence_brief":evidence_brief(session,settings),
            "context_load": context_load_for_date(session, settings, today),
        }
    if view == "history":
        rows = list(session.scalars(select(Event).where(Event.user_id == settings.user_id).order_by(Event.created_at.desc()).limit(100)))
        from .privacy import cloud_safe_payload
        from .services.records import serialize_event
        return {"events": [serialize_event(item) for item in rows]}
    if view == "connections":
        rows = list(session.scalars(select(ConnectionStatus).order_by(ConnectionStatus.integration)))
        from .services.connections import active_connection_snapshots
        return {"connections": active_connection_snapshots(rows, settings, session)}
    if view == "privacy":
        count = session.scalar(select(func.count()).select_from(EncryptedEnvelope).where(EncryptedEnvelope.user_id == settings.user_id)) or 0
        oldest = session.scalar(select(func.min(EncryptedEnvelope.expires_at)).where(EncryptedEnvelope.user_id == settings.user_id))
        return {"pending_envelopes": count, "next_expiration": oldest.isoformat() if oldest else None, "default_retention_days": settings.envelope_retention_days, "maximum_vacation_days": settings.envelope_vacation_max_days}
    if view == "system":
        pending = session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.status == "pending")) or 0
        failed = session.scalar(select(func.count()).select_from(ProjectionOutbox).where(ProjectionOutbox.last_error.is_not(None))) or 0
        breakdown = session.execute(
            select(
                ProjectionOutbox.target,
                ProjectionOutbox.status,
                ProjectionOutbox.last_error,
                func.count(),
            ).group_by(
                ProjectionOutbox.target,
                ProjectionOutbox.status,
                ProjectionOutbox.last_error,
            )
        ).all()
        return {
            "pending_jobs": pending,
            "jobs_with_errors": failed,
            "job_breakdown": [
                {
                    "target": target,
                    "status": status,
                    "error_category": error,
                    "count": count,
                }
                for target, status, error, count in breakdown
            ],
            "openai_estimated_month_usd": float(current_month_estimated_usd(session)),
            "openai_alert_usd": settings.openai_monthly_alert_usd,
            "openai_hard_ceiling_usd": settings.openai_monthly_hard_ceiling_usd,
        }
    raise HTTPException(status_code=404, detail="Unknown dashboard view")


@app.get("/v1/dashboard/{view}")
def dashboard(
    view: str,
    days: int = Query(default=30, ge=7, le=366),
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    if view == 'trends':
        return dashboard_projection.trends(session, settings, days)
    return _dashboard_view(session, settings, view)


@app.get("/v1/connections/status")
def connection_status(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    return _dashboard_view(session, settings, "connections")


@app.get("/oauth/google/start")
def google_oauth_start(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    _require(settings.core_service_secret, authorization)
    url = begin_oauth(session, settings)
    session.commit()
    return {"authorization_url": url}


@app.get("/oauth/google/callback")
def google_oauth_callback(
    request: Request,
    state: str,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    # Railway terminates TLS before forwarding the request to the container, so
    # request.url may appear as http:// internally. OAuthlib correctly rejects
    # that as insecure. Rebuild the response URL from the configured public
    # HTTPS origin while preserving Google's query string.
    callback_url = (
        f"{settings.public_base_url.rstrip('/')}/oauth/google/callback"
        f"?{request.url.query}"
    )
    finish_oauth(session, settings, state, callback_url)
    session.commit()
    return HTMLResponse("<h1>Google connected</h1><p>You can close this window.</p>")


@app.get("/launch/health-sync")
def health_sync_help():
    return HTMLResponse(
        """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Ahsan OS Health Sync</title></head>
        <body style="font-family:system-ui;background:#090d18;color:#e8faff;padding:2rem">
        <h1>Sync Apple Health</h1>
        <p>Unlock this iPhone, open PulsHealth, and leave it open until its sync finishes.</p>
        <p>Ahsan OS will keep missing categories unknown; it will never turn them into zero.</p>
        </body></html>"""
    )


@app.get("/launch/ahsan-sync")
def legacy_health_sync_help():
    return RedirectResponse(url="/launch/health-sync", status_code=307)


def _digital_device(session,settings,authorization):
    from .services.digital_activity import authenticate
    try:
        if not authorization or not authorization.startswith('Bearer '):raise PermissionError()
        return authenticate(session,settings,(authorization or '').removeprefix('Bearer '))
    except PermissionError:raise HTTPException(401,'Invalid collector credential') from None

@app.get('/v1/digital-activity/config')
def digital_collector_config(authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    from .services.digital_activity import device_config
    row=_digital_device(session,settings,authorization)
    return device_config(session,settings,row)

@app.get('/v1/digital-activity/domain-audit')
def digital_domain_audit(date_from:str,date_to:str,domain:str|None=None,category:str|None=None,
    device_id:str|None=None,session_gap_minutes:int=Query(default=5,ge=1,le=120),
    limit:int=Query(default=50,ge=1,le=200),cursor:str|None=Query(default=None,max_length=4096),
    policy_revision:int|None=Query(default=None,ge=0),authorization:str|None=Header(default=None),
    session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.digital_domain_audit import read
    try:return read(session,settings,{'date_from':date_from,'date_to':date_to,'domain':domain,
        'category':category,'device_id':device_id,'session_gap_minutes':session_gap_minutes,
        'limit':limit,'cursor':cursor,'policy_revision':policy_revision})
    except ValueError:raise HTTPException(422,'Invalid, changed or expired domain audit; restart pagination with current filters') from None

@app.post('/v1/digital-activity/sync/{device_id}')
def digital_request_sync(device_id:str,authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    from .services.digital_activity import request_sync
    try:
        result=request_sync(session,settings,device_id);session.commit();return result
    except (ValueError,PermissionError):
        session.rollback();raise HTTPException(409,'Collector unavailable, paused, revoked or logging disabled') from None

@app.post('/v1/digital-activity/sync-result')
async def digital_sync_result(request:Request,authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    row=_digital_device(session,settings,authorization)
    from .services.digital_activity import sync_result
    body=await request.body()
    if len(body)>1000:raise HTTPException(413,'Sync result too large')
    try:
        result=sync_result(session,settings,row,json.loads(body));session.commit();return result
    except (ValueError,TypeError,KeyError):
        session.rollback();raise HTTPException(409,'Sync request changed or invalid') from None

@app.post('/v1/digital-activity/ingest')
async def digital_collector_ingest(request:Request,authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    from .services.digital_activity import ingest
    row=_digital_device(session,settings,authorization)
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>256000:raise HTTPException(413,'Digital batch too large')
    try:
        result=ingest(session,settings,row,json.loads(body));session.commit();return result
    except PermissionError:
        session.rollback();raise HTTPException(403,'Collector paused/revoked or capability disabled') from None
    except (ValueError,TypeError,KeyError):
        session.rollback();raise HTTPException(409,'Invalid, conflicting, excluded or stale-policy batch; refresh config') from None

@app.post('/v1/digital-activity/revoke')
def digital_collector_revoke(authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    from .services.owner_lock import lock_owner
    row=_digital_device(session,settings,authorization);lock_owner(session,settings.user_id)
    row.status='revoked';row.proposal={**row.proposal,'revision':row.proposal['revision']+1}
    session.commit();return {'state':'revoked','notice':'Only this collector credential was revoked. Existing evidence retained.'}

@app.post('/v1/digital-activity/heartbeat')
async def digital_collector_heartbeat(request:Request,authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    from .services.owner_lock import lock_owner
    row=_digital_device(session,settings,authorization)
    body=await request.body()
    if len(body)>1000:raise HTTPException(413,'Heartbeat too large')
    try:
        p=json.loads(body)
        if set(p)!={'state','buffered','bridge_version'} or p['state'] not in {'running','paused'} or type(p['buffered'])!=int or not 0<=p['buffered']<=8640 or p['bridge_version']!='1':raise ValueError()
    except (ValueError,TypeError):raise HTTPException(422,'Invalid heartbeat') from None
    lock_owner(session,settings.user_id)
    row.proposal={**row.proposal,'last_seen_at':datetime.now(timezone.utc).isoformat(),'collector_state':p['state'],'buffered':p['buffered']}
    session.commit();return {'state':'acknowledged'}

@app.get('/v1/digital-activity/receipt')
def digital_collector_receipt(start:int,fingerprint:str,authorization:str|None=Header(default=None),session:Session=Depends(get_session),settings:Settings=Depends(get_settings)):
    from .models import CoachAction
    row=_digital_device(session,settings,authorization)
    if start%300 or not re.fullmatch('[a-f0-9]{64}',fingerprint):raise HTTPException(422,'Invalid interval identity')
    item=session.scalar(select(CoachAction).where(CoachAction.user_id==settings.user_id,CoachAction.idempotency_key=='digital:'+row.action_id+':'+str(start)))
    if not item:return {'state':'not_stored'}
    return {'state':'already_stored' if hmac.compare_digest(item.proposal['fingerprint'],fingerprint) else 'conflict','batch_id':item.action_id}

@app.get('/v1/digital-activity/installer')
def digital_collector_installer(authorization:str|None=Header(default=None),settings:Settings=Depends(get_settings)):
    _require(settings.core_service_secret,authorization)
    import io,zipfile
    from pathlib import Path
    from fastapi.responses import Response
    folder=Path(__file__).resolve().parent.parent/'integrations/activitywatch'
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        for name in ('bridge.py','Setup.ps1','Start Setup.cmd','Control.ps1','README.md'):
            if not (folder/name).is_file():raise HTTPException(503,'Installer package unavailable')
            if name=='bridge.py':
                content=(folder/name).read_text(encoding='utf-8')
                content=re.sub(r'^API=.*$',lambda _: 'API='+repr(settings.public_base_url.rstrip('/')),content,count=1,flags=re.MULTILINE)
                z.writestr(name,content)
            else:z.write(folder/name,name)
    return Response(out.getvalue(),media_type='application/zip',headers={'Content-Disposition':'attachment; filename="AhsanOS-Digital-Bridge.zip"','Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})
