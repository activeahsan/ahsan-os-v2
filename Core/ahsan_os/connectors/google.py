from __future__ import annotations

import base64
import hashlib
import io
import json
import secrets
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crypto import decrypt_secret, encrypt_secret
from ..models import CalendarLink, Commitment, ConnectionStatus, IntegrationCredential, JobRun, SyncCursor, utc_now
from ..models import Event, Metric, ProjectionOutbox
from ..schemas import EventCreate, PrivacyClass, SheetCorrectionIn
from ..operational_time import ensure_aware
from ..settings import Settings
from ..services.event_store import create_event, queue_projection
from ..services.connections import record_connection


SCOPES = [
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
]

BACKUP_FOLDER_NAME = "Ahsan OS Encrypted Backups"
BACKUP_RETENTION = {"daily": 7, "weekly": 4, "monthly": 6}

class CalendarConflict(RuntimeError):
    """A provider conflict needs review, not blind rescheduling."""


def _client_config(settings: Settings) -> dict[str, Any]:
    if not settings.google_client_id or not settings.google_client_secret:
        raise RuntimeError("Google OAuth client is not configured")
    return {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_oauth_redirect_uri],
        }
    }


def begin_oauth(session: Session, settings: Settings) -> str:
    if not settings.google_token_encryption_key:
        raise RuntimeError("Google token encryption key is not configured")
    state = secrets.token_urlsafe(32)
    flow = Flow.from_client_config(_client_config(settings), scopes=SCOPES, state=state)
    flow.redirect_uri = settings.google_oauth_redirect_uri
    authorization_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    if not flow.code_verifier:
        raise RuntimeError("Google OAuth did not generate a PKCE verifier")
    encrypted_verifier = base64.urlsafe_b64encode(
        encrypt_secret(flow.code_verifier.encode("utf-8"), settings.google_token_encryption_key)
    ).decode("ascii")
    session.add(
        JobRun(
            job_name="google_oauth_state",
            status="pending",
            detail={
                "state_hash": hashlib.sha256(state.encode()).hexdigest(),
                "code_verifier": encrypted_verifier,
            },
        )
    )
    return authorization_url


def finish_oauth(session: Session, settings: Settings, state: str, authorization_response: str) -> None:
    state_hash = hashlib.sha256(state.encode()).hexdigest()
    cutoff = utc_now() - timedelta(minutes=15)
    state_rows = list(session.scalars(
        select(JobRun)
        .where(
            JobRun.job_name == "google_oauth_state",
            JobRun.status == "pending",
            JobRun.started_at >= cutoff,
        )
        .order_by(JobRun.started_at.desc())
    ))
    state_row = next(
        (row for row in state_rows if row.detail.get("state_hash") == state_hash),
        None,
    )
    if state_row is None:
        raise ValueError("invalid or expired OAuth state")
    encrypted_verifier = state_row.detail.get("code_verifier")
    if not encrypted_verifier or not settings.google_token_encryption_key:
        raise ValueError("OAuth verifier is missing or expired")
    flow = Flow.from_client_config(_client_config(settings), scopes=SCOPES, state=state)
    flow.redirect_uri = settings.google_oauth_redirect_uri
    flow.code_verifier = decrypt_secret(
        base64.urlsafe_b64decode(encrypted_verifier.encode("ascii")),
        settings.google_token_encryption_key,
    ).decode("utf-8")
    flow.fetch_token(authorization_response=authorization_response)
    if not settings.google_token_encryption_key:
        raise RuntimeError("Google token encryption key is not configured")
    token_json = flow.credentials.to_json().encode("utf-8")
    ciphertext = encrypt_secret(token_json, settings.google_token_encryption_key)
    credential = session.get(IntegrationCredential, "google")
    if credential is None:
        credential = IntegrationCredential(integration="google", ciphertext=ciphertext)
        session.add(credential)
    else:
        credential.ciphertext = ciphertext
        credential.updated_at = utc_now()
    state_row.status = "completed"
    state_row.finished_at = utc_now()
    state_row.detail = {"state_hash": state_hash}
    requeue_google_projections(session, settings.user_id, authorization_restored=True)
    for integration in ('google_sheets','google_calendar','google_drive'):
        record_connection(session,integration,status='configured',failure_category=None,manual_intervention_required=False)
    session.flush()


def requeue_google_projections(session: Session, user_id: str, *, authorization_restored: bool = False) -> int:
    """Make failed Google projections immediately eligible after reconnection."""
    jobs = list(
        session.scalars(
            select(ProjectionOutbox).join(Event,Event.event_id==ProjectionOutbox.event_id).where(
                Event.user_id==user_id,
                ProjectionOutbox.status.in_(("pending", "blocked")),
                ProjectionOutbox.target.in_(("sheets", "calendar")),
            )
        )
    )
    eligible=[job for job in jobs if job.last_error!='calendar_conflict'
              and (authorization_restored or job.last_error not in ('authorization_required','RefreshError'))]
    for job in eligible:
        job.status = 'pending'
        job.available_at = utc_now()
        job.locked_at = None
        job.last_error = None
    session.flush()
    return len(eligible)


def google_credentials(session: Session, settings: Settings) -> Credentials:
    credential = session.get(IntegrationCredential, "google")
    if credential is None or not settings.google_token_encryption_key:
        raise RuntimeError("Google is not connected")
    payload = decrypt_secret(credential.ciphertext, settings.google_token_encryption_key).decode("utf-8")
    # Preserve the granted scopes; requested scopes are not proof of authorization.
    return Credentials.from_authorized_user_info(json.loads(payload))


def verify_sheets_retry_access(session: Session, settings: Settings) -> None:
    """Read-only validation before an explicitly confirmed, single-job retry."""
    credentials=google_credentials(session,settings)
    if not credentials.has_scopes(['https://www.googleapis.com/auth/spreadsheets']):
        raise RuntimeError('Sheets authorization requires reconnection')
    service=build('sheets','v4',credentials=credentials,cache_discovery=False)
    # Confirms current token/refresh and access to the actual configured sheet.
    # A later write can still fail for permission/quota; the worker records that separately.
    service.spreadsheets().get(spreadsheetId=settings.google_sheet_id,fields='spreadsheetId').execute()


def _drive_backup_folder(service) -> str:
    marker = "appProperties has { key='ahsan_os_backup_folder' and value='true' }"
    response = service.files().list(
        q=f"mimeType='application/vnd.google-apps.folder' and trashed=false and {marker}",
        spaces="drive",
        fields="files(id,name)",
        pageSize=10,
    ).execute()
    folders = response.get("files", [])
    if folders:
        return folders[0]["id"]
    created = service.files().create(
        body={
            "name": BACKUP_FOLDER_NAME,
            "mimeType": "application/vnd.google-apps.folder",
            "appProperties": {"ahsan_os_backup_folder": "true"},
        },
        fields="id",
    ).execute()
    return created["id"]


def upload_encrypted_backup(
    session: Session,
    settings: Settings,
    *,
    filename: str,
    tier: str,
    sha256_hex: str,
    payload: bytes | None = None,
    encrypted_path: str | None = None,
    include_file_id: bool = False,
    defer_retention: bool = False,
) -> dict[str, Any]:
    """Upload one already-encrypted archive and enforce cloud retention."""
    if tier not in BACKUP_RETENTION:
        raise ValueError("unsupported backup tier")
    if (payload is None)==(encrypted_path is None):raise ValueError('One encrypted backup source required')
    from ..services.stream_backup import digest_file
    actual=digest_file(encrypted_path) if encrypted_path else hashlib.sha256(payload).hexdigest()
    if actual != sha256_hex:
        raise ValueError("backup checksum mismatch")

    service = build("drive", "v3", credentials=google_credentials(session, settings), cache_discovery=False)
    folder_id = _drive_backup_folder(service)
    duplicate = service.files().list(
        q=(
            f"'{folder_id}' in parents and trashed=false and "
            f"appProperties has {{ key='tier' and value='{tier}' }} and "
            f"appProperties has {{ key='sha256' and value='{sha256_hex}' }}"
        ),
        spaces="drive",
        fields="files(id,name)",
        pageSize=10,
    ).execute().get("files", [])
    if duplicate:
        record_connection(session, "google_drive", status="connected", success=True, details={"deduplicated": True})
        session.flush()
        result={"status": "deduplicated", "filename": duplicate[0].get("name", filename)}
        if include_file_id:result['file_id']=duplicate[0]['id']
        return result

    from googleapiclient.http import MediaFileUpload
    media = (MediaFileUpload(encrypted_path,mimetype='application/octet-stream',chunksize=1024*1024,resumable=True)
             if encrypted_path else MediaIoBaseUpload(io.BytesIO(payload), mimetype="application/octet-stream", resumable=False))
    created = service.files().create(
        body={
            "name": filename,
            "parents": [folder_id],
            "appProperties": {
                "ahsan_os_backup": "true",
                "tier": tier,
                "sha256": sha256_hex,
            },
        },
        media_body=media,
        fields="id,name,createdTime",
    ).execute()

    if defer_retention:
        return {'status':'uploaded','filename':created.get('name',filename),'pruned':0,'file_id':created['id']}

    existing = service.files().list(
        q=(
            f"'{folder_id}' in parents and trashed=false and "
            f"appProperties has {{ key='ahsan_os_backup' and value='true' }} and "
            f"appProperties has {{ key='tier' and value='{tier}' }}"
        ),
        spaces="drive",
        fields="files(id,name,createdTime)",
        orderBy="createdTime desc",
        pageSize=100,
    ).execute().get("files", [])
    pruned = 0
    for expired in existing[BACKUP_RETENTION[tier]:]:
        service.files().delete(fileId=expired["id"]).execute()
        pruned += 1

    record_connection(
        session,
        "google_drive",
        status="connected",
        success=True,
        details={"filename": created.get("name", filename), "tier": tier, "pruned": pruned},
    )
    session.flush()
    result={"status": "uploaded", "filename": created.get("name", filename), "pruned": pruned}
    if include_file_id:result['file_id']=created['id']
    return result


def download_encrypted_backup(session,settings,file_id):
    service=build('drive','v3',credentials=google_credentials(session,settings),cache_discovery=False)
    payload=service.files().get_media(fileId=file_id).execute()
    if not isinstance(payload,bytes) or len(payload)>512*1024*1024:
        raise ValueError('Backup download invalid')
    return payload


def download_encrypted_backup_file(session,settings,file_id,path):
    """Bounded transport to an encrypted-only file, without an in-memory copy."""
    from googleapiclient.http import MediaIoBaseDownload
    service=build('drive','v3',credentials=google_credentials(session,settings),cache_discovery=False)
    with open(path,'xb') as out:
        downloader=MediaIoBaseDownload(out,service.files().get_media(fileId=file_id),chunksize=1024*1024)
        done=False
        while not done:
            _,done=downloader.next_chunk(num_retries=2)
            if out.tell()>1024*1024*1024:raise ValueError('Backup download exceeds bound')


def prune_verified_backup_tier(session,settings,tier):
    if tier not in BACKUP_RETENTION:raise ValueError('unsupported backup tier')
    service=build('drive','v3',credentials=google_credentials(session,settings),cache_discovery=False)
    folder=_drive_backup_folder(service)
    rows=service.files().list(q=f"'{folder}' in parents and trashed=false and appProperties has {{ key='ahsan_os_backup' and value='true' }} and appProperties has {{ key='tier' and value='{tier}' }}",
        fields='files(id,createdTime)',orderBy='createdTime desc',pageSize=100).execute().get('files',[])
    for row in rows[BACKUP_RETENTION[tier]:]:service.files().delete(fileId=row['id']).execute()


def ensure_ahsan_calendar(session: Session, settings: Settings) -> str:
    service = build("calendar", "v3", credentials=google_credentials(session, settings), cache_discovery=False)
    page_token = None
    while True:
        response = service.calendarList().list(pageToken=page_token).execute()
        for calendar in response.get("items", []):
            if calendar.get("summary") == "Ahsan OS":
                return calendar["id"]
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    created = service.calendars().insert(body={"summary": "Ahsan OS", "timeZone": settings.operational_timezone}).execute()
    return created["id"]


def google_event_id(commitment_id: str) -> str:
    # Google event IDs accept base32hex characters a-v and 0-9.
    digest = hashlib.sha256(commitment_id.encode("utf-8")).digest()
    return base64.b32hexencode(digest).decode("ascii").lower().rstrip("=")[:40]


def cancel_calendar_event(session: Session, settings: Settings, commitment: Commitment):
    link=session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==commitment.commitment_id))
    if not link:return
    service=build('calendar','v3',credentials=google_credentials(session,settings),cache_discovery=False)
    try:
        service.events().patch(calendarId=link.calendar_id,eventId=link.google_event_id,
            body={'status':'cancelled'},sendUpdates='none').execute()
    except Exception as exc:
        if getattr(getattr(exc,'resp',None),'status',None) not in (404,410):raise
    link.last_synced_at=utc_now()


def upsert_calendar_event(session: Session, settings: Settings, commitment: Commitment) -> CalendarLink:
    if not commitment.scheduled_start_utc or not commitment.scheduled_end_utc:
        raise ValueError("commitment has no scheduled time")
    calendar_id = settings.google_calendar_id or ensure_ahsan_calendar(session, settings)
    event_id = google_event_id(commitment.commitment_id)
    service = build("calendar", "v3", credentials=google_credentials(session, settings), cache_discovery=False)
    start=ensure_aware(commitment.scheduled_start_utc).astimezone(timezone.utc)
    end=ensure_aware(commitment.scheduled_end_utc).astimezone(timezone.utc)
    overlaps=service.events().list(calendarId=calendar_id,timeMin=start.isoformat(),timeMax=end.isoformat(),
        singleEvents=True,maxResults=250).execute()
    if overlaps.get('nextPageToken') or any(e.get('id')!=event_id and e.get('status')!='cancelled'
        and e.get('transparency')!='transparent' for e in overlaps.get('items',[])):
        raise CalendarConflict('Calendar slot requires conflict review')
    body = {
        "id": event_id,
        "summary": commitment.title,
        "start": {"dateTime": start.isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": end.isoformat(), "timeZone": "UTC"},
        "visibility": "private",
        'reminders': {'useDefault': False, 'overrides': [{'method':'popup','minutes':15}]},
        "extendedProperties": {"private": {"ahsan_os_commitment_id": commitment.commitment_id}},
    }
    try:
        event = service.events().insert(calendarId=calendar_id, body=body, sendUpdates="none").execute()
    except Exception as exc:
        if getattr(exc, "status_code", None) != 409 and getattr(getattr(exc, "resp", None), "status", None) != 409:
            raise
        existing_link=session.scalar(select(CalendarLink).where(CalendarLink.commitment_id==commitment.commitment_id))
        patch=service.events().patch(calendarId=calendar_id, eventId=event_id, body=body, sendUpdates="none")
        if existing_link and existing_link.google_etag:
            patch.headers['If-Match']=existing_link.google_etag
        try:
            event=patch.execute()
        except Exception as update_error:
            if getattr(getattr(update_error,'resp',None),'status',None)==412:
                raise CalendarConflict('Calendar was changed on another device') from None
            raise
    link = session.scalar(
        select(CalendarLink).where(
            CalendarLink.calendar_id == calendar_id,
            CalendarLink.google_event_id == event_id,
        )
    )
    if link is None:
        link = CalendarLink(
            commitment_id=commitment.commitment_id,
            calendar_id=calendar_id,
            google_event_id=event_id,
        )
        session.add(link)
    link.google_etag = event.get("etag")
    link.last_synced_at = utc_now()
    session.flush()
    return link


def _calendar_datetime(value: dict[str, Any], timezone_name: str) -> datetime:
    if value.get("dateTime"):
        return ensure_aware(datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))).astimezone(timezone.utc)
    if value.get("date"):
        local = datetime.combine(date.fromisoformat(value["date"]), time.min, ZoneInfo(value.get("timeZone") or timezone_name))
        return local.astimezone(timezone.utc)
    raise ValueError("calendar event has no start or end")


def _connection(session: Session, name: str) -> ConnectionStatus:
    row = session.get(ConnectionStatus, name)
    if row is None:
        row = ConnectionStatus(integration=name, status="not_connected")
        session.add(row)
        session.flush()
    return row


def reconcile_calendar(session: Session, settings: Settings, *, reset_cursor: bool = False) -> int:
    """Import edits from the dedicated calendar without echoing them back to Google."""
    if session.get(IntegrationCredential, "google") is None:
        return 0
    connection = _connection(session, "google_calendar")
    connection.last_attempt_at = utc_now()
    try:
        calendar_id = settings.google_calendar_id or ensure_ahsan_calendar(session, settings)
        cursor_key = f"calendar:{calendar_id}"
        cursor = session.scalar(
            select(SyncCursor).where(
                SyncCursor.worker_id == "google-calendar",
                SyncCursor.target == cursor_key,
            )
        )
        if cursor is None:
            cursor = SyncCursor(worker_id="google-calendar", target=cursor_key, cursor_value="")
            session.add(cursor)
            session.flush()
        if reset_cursor:
            cursor.cursor_value = ""

        service = build("calendar", "v3", credentials=google_credentials(session, settings), cache_discovery=False)
        page_token = None
        imported = 0
        next_sync_token = None
        while True:
            request: dict[str, Any] = {
                "calendarId": calendar_id,
                "singleEvents": True,
                "showDeleted": True,
                "maxResults": 2500,
                "pageToken": page_token,
            }
            if cursor.cursor_value:
                request["syncToken"] = cursor.cursor_value
            else:
                request["timeMin"] = (utc_now() - timedelta(days=90)).isoformat()
            try:
                response = service.events().list(**request).execute()
            except Exception as exc:
                status_code = getattr(exc, "status_code", None) or getattr(getattr(exc, "resp", None), "status", None)
                if status_code == 410 and cursor.cursor_value and not reset_cursor:
                    cursor.cursor_value = ""
                    session.flush()
                    return reconcile_calendar(session, settings, reset_cursor=True)
                raise

            for google_event in response.get("items", []):
                google_event_id = google_event.get("id")
                if not google_event_id:
                    continue
                private = (google_event.get("extendedProperties") or {}).get("private") or {}
                commitment_id = private.get("ahsan_os_commitment_id")
                link = session.scalar(
                    select(CalendarLink).where(
                        CalendarLink.calendar_id == calendar_id,
                        CalendarLink.google_event_id == google_event_id,
                    )
                )
                commitment = session.get(Commitment, commitment_id) if commitment_id else None
                if commitment is None and link is not None:
                    commitment = session.get(Commitment, link.commitment_id)

                if commitment and commitment.archived_at:
                    if link:
                        link.google_etag=google_event.get('etag');link.last_synced_at=utc_now()
                    continue  # External schedule edits cannot clear archive tombstones.

                source_event_id = f"{google_event_id}:{google_event.get('etag') or google_event.get('updated', 'unknown')}"
                if google_event.get("status") == "cancelled":
                    if commitment is not None and commitment.status not in {"cancelled", "completed"}:
                        event, created = create_event(
                            session,
                            EventCreate(
                                source="google_calendar",
                                source_event_id=source_event_id,
                                event_type="calendar.commitment_cancelled",
                                occurred_at_utc=utc_now(),
                                source_timezone=settings.operational_timezone,
                                operational_timezone=settings.operational_timezone,
                                privacy_class=PrivacyClass.NON_SENSITIVE,
                                payload={"safe_summary": "Calendar commitment cancelled.", "commitment_id": commitment.commitment_id},
                                confidence=1,
                            ),
                            settings,
                        )
                        if created:
                            commitment.status = "cancelled"
                            commitment.revision += 1
                            commitment.updated_at = utc_now()
                            for target in ("dashboard", "sheets", "obsidian"):
                                queue_projection(session, event_id=event.event_id, target=target, job_type="calendar_import", payload={"event_id": event.event_id}, dedupe_key=f"calendar-import:{event.event_id}:{target}")
                            imported += 1
                    continue

                start = _calendar_datetime(google_event.get("start") or {}, settings.operational_timezone)
                end = _calendar_datetime(google_event.get("end") or {}, settings.operational_timezone)
                title = str(google_event.get("summary") or "Calendar block")[:1000]
                current_start = (
                    ensure_aware(commitment.scheduled_start_utc).astimezone(timezone.utc)
                    if commitment and commitment.scheduled_start_utc
                    else None
                )
                current_end = (
                    ensure_aware(commitment.scheduled_end_utc).astimezone(timezone.utc)
                    if commitment and commitment.scheduled_end_utc
                    else None
                )
                changed = commitment is None or current_start != start or current_end != end
                if not changed:
                    if link:
                        link.google_etag = google_event.get("etag")
                        link.last_synced_at = utc_now()
                    continue

                event, created = create_event(
                    session,
                    EventCreate(
                        source="google_calendar",
                        source_event_id=source_event_id,
                        event_type="calendar.schedule_changed" if commitment else "calendar.commitment_imported",
                        occurred_at_utc=utc_now(),
                        source_timezone=google_event.get("start", {}).get("timeZone") or settings.operational_timezone,
                        operational_timezone=settings.operational_timezone,
                        privacy_class=PrivacyClass.NON_SENSITIVE,
                        payload={"safe_summary": title, "google_event_id": google_event_id},
                        confidence=1,
                    ),
                    settings,
                )
                if not created:
                    continue
                if commitment is None:
                    commitment = Commitment(
                        event_id=event.event_id,
                        title=title,
                        pillar="personal",
                        status="confirmed",
                        scheduled_start_utc=start,
                        scheduled_end_utc=end,
                    )
                    session.add(commitment)
                    session.flush()
                else:
                    commitment.scheduled_start_utc = start
                    commitment.scheduled_end_utc = end
                    # Calendar owns schedule, not the owner's completion state.
                    if commitment.status not in {"completed", "cancelled"}:
                        commitment.status = "confirmed"
                    commitment.revision += 1
                    commitment.updated_at = utc_now()
                if link is None:
                    link = CalendarLink(commitment_id=commitment.commitment_id, calendar_id=calendar_id, google_event_id=google_event_id)
                    session.add(link)
                link.google_etag = google_event.get("etag")
                link.last_synced_at = utc_now()
                for target in ("dashboard", "sheets", "obsidian"):
                    queue_projection(session, event_id=event.event_id, target=target, job_type="calendar_import", payload={"event_id": event.event_id}, dedupe_key=f"calendar-import:{event.event_id}:{target}")
                imported += 1

            page_token = response.get("nextPageToken")
            next_sync_token = response.get("nextSyncToken") or next_sync_token
            if not page_token:
                break
        if next_sync_token:
            cursor.cursor_value = next_sync_token
            cursor.updated_at = utc_now()
        connection.status = "connected"
        connection.last_success_at = utc_now()
        connection.failure_category = None
        connection.manual_intervention_required = False
        connection.updated_at = utc_now()
        session.flush()
        return imported
    except Exception as exc:
        connection.status = "error"
        connection.failure_category = type(exc).__name__
        connection.manual_intervention_required = True
        connection.updated_at = utc_now()
        session.flush()
        raise


def append_event_to_sheet(session: Session, settings: Settings, event) -> None:
    if not settings.google_sheet_id:
        raise RuntimeError("Google Sheet is not configured")
    from ..services.metric_resolution import resolve_metrics
    from ..services.records import serialize_event
    service = build("sheets", "v4", credentials=google_credentials(session, settings), cache_discovery=False)
    values_service=service.spreadsheets().values()
    def literal(value):
        return "'"+value if isinstance(value,str) and value[:1] in {"=","+","-","@"} else value
    def append(tab,rows,width):
        if rows:values_service.append(spreadsheetId=settings.google_sheet_id,range=f"'{tab}'!A:{width}",
            valueInputOption="RAW",insertDataOption="INSERT_ROWS",body={"values":[[literal(v) for v in row] for row in rows]}).execute()
    existing=values_service.get(spreadsheetId=settings.google_sheet_id,range="'Events Export'!A2:A",valueRenderOption="UNFORMATTED_VALUE").execute().get("values",[])
    if not any(row and str(row[0])==event.event_id for row in existing):
        safe=serialize_event(event)
        append("Events Export",[[event.event_id,event.operational_date.isoformat(),event.event_type,event.source,
            event.privacy_class,safe["payload"].get("safe_summary",""),float(event.confidence),event.created_at.isoformat()]],"H")
    # Always reconcile secondary projections, even if Events Export was written before a crash.
    root=event
    seen=set()
    while root.supersedes_event_id and root.event_id not in seen:
        seen.add(root.event_id)
        parent=session.get(Event,root.supersedes_event_id)
        if parent is None or parent.user_id!=event.user_id:break
        root=parent
    days=list(session.scalars(select(Metric.operational_date).where(Metric.event_id==root.event_id))) or [root.operational_date]
    records=[r for r in resolve_metrics(session,event.user_id,min(days),max(days))
        if r["original_event_id"]==root.event_id and r["is_current"]]
    metadata=service.spreadsheets().get(spreadsheetId=settings.google_sheet_id,fields="sheets.properties").execute()
    titles={s["properties"]["title"] for s in metadata.get("sheets",[])}
    def ensure(tab):
        if tab in titles:return
        response=service.spreadsheets().batchUpdate(spreadsheetId=settings.google_sheet_id,body={"requests":[{"addSheet":{"properties":{"title":tab}}}]}).execute()
        sheet_id=response["replies"][0]["addSheet"]["properties"]["sheetId"]
        service.spreadsheets().batchUpdate(spreadsheetId=settings.google_sheet_id,body={"requests":[{"addProtectedRange":{"protectedRange":{"range":{"sheetId":sheet_id},"description":"Core-generated telemetry","warningOnly":False}}}]}).execute()
        titles.add(tab)
    domain_tabs={"business":"Business KPI","work":"Work KPI","health":"Health","ca_studies":"CA Studies","learning":"Learning","finance":"Finance"}
    for tab in ["Daily Metrics",*domain_tabs.values()]:
        selected=records if tab=="Daily Metrics" else [r for r in records if domain_tabs.get(r["pillar"])==tab]
        if not selected:continue
        ensure(tab)
        existing_rows=values_service.get(spreadsheetId=settings.google_sheet_id,range=f"'{tab}'!A2:K",valueRenderOption="UNFORMATTED_VALUE").execute().get("values",[])
        header=["Operational date","Metric","Value","Unit","Measurement source","Observed at","Updated at","Confidence","Projection time","Evidence ID","Metric ID"]
        updates=[{'range':f"'{tab}'!A1:K1",'values':[header]}]
        pending=[]
        for r in selected:
            row=[r["date"],r["name"],r["value"],r["unit"],r["measurement_source"],r["observed_at"],
                 event.created_at.isoformat(),r["confidence"],utc_now().isoformat(),r["event_id"],r["metric_id"]]
            index=next((i for i,v in enumerate(existing_rows) if len(v)>10 and str(v[10])==r["metric_id"]),None)
            if index is None:
                index=next((i for i,v in enumerate(existing_rows) if len(v)>9 and str(v[0])==r['date'] and str(v[9])==root.event_id and str(v[1]) in (r["name"],r["original_name"])),None)
            if index is None:pending.append(row)
            else:updates.append({'range':f"'{tab}'!A{index+2}:K{index+2}",'values':[[literal(v) for v in row]]})
        # One atomic values request per tab instead of a request per metric.
        # This retains metric identity/deduplication and reduces quota pressure.
        values_service.batchUpdate(spreadsheetId=settings.google_sheet_id,
            body={'valueInputOption':'RAW','data':updates}).execute()
        append(tab,pending,"K")
    record_connection(session,"google_sheets",status="connected",success=True,details={"spreadsheet_id":settings.google_sheet_id})


def sheets_service(session: Session, settings: Settings):
    return build("sheets", "v4", credentials=google_credentials(session, settings), cache_discovery=False)


def _parse_sheet_datetime(value: Any, timezone_name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return ensure_aware(parsed, timezone_name)


def reconcile_sheet_corrections(session: Session, settings: Settings) -> int:
    if not settings.google_sheet_id:
        return 0
    from ..services.corrections import apply_sheet_correction

    service = sheets_service(session, settings)
    response = service.spreadsheets().values().get(
        spreadsheetId=settings.google_sheet_id,
        range="Corrections!A5:K1000",
        valueRenderOption="UNFORMATTED_VALUE",
    ).execute()
    rows = response.get("values", [])
    updates = []
    processed = 0
    for offset, row in enumerate(rows, start=5):
        padded = row + [""] * (11 - len(row))
        correction_id, target_id, field, new_value, reason, effective_at, revision, status_value, *_ = padded
        if not correction_id or status_value not in ("", "pending", "error"):
            continue
        try:
            payload = SheetCorrectionIn(
                correction_id=str(correction_id),
                target_record_id=str(target_id),
                field=str(field),
                new_value=new_value,
                reason=str(reason),
                effective_at=_parse_sheet_datetime(effective_at, settings.operational_timezone),
                revision=int(revision),
            )
            stored, _, _ = apply_sheet_correction(session, payload, settings)
            updates.append(
                {
                    "range": f"Corrections!H{offset}:K{offset}",
                    "values": [[stored.status, stored.error or "", stored.submitted_at.isoformat(), stored.processed_at.isoformat() if stored.processed_at else ""]],
                }
            )
            processed += 1
        except Exception as exc:
            updates.append(
                {
                    "range": f"Corrections!H{offset}:K{offset}",
                    "values": [["error", type(exc).__name__, "", utc_now().isoformat()]],
                }
            )
    if updates:
        service.spreadsheets().values().batchUpdate(
            spreadsheetId=settings.google_sheet_id,
            body={"valueInputOption": "RAW", "data": updates},
        ).execute()
    record_connection(session, "google_sheets", status="connected", success=True, details={"corrections_processed": processed})
    session.flush()
    return processed
