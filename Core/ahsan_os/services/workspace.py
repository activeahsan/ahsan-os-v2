"""Explicit workspace allowlist. No account-wide file search or backup operations."""
import re
from datetime import datetime, time, timedelta, timezone
from sqlalchemy import select
from ..models import Profile, SyncCursor
from ..connectors.google import google_credentials, build


def resources(session,settings):
    profile=session.get(Profile,settings.user_id)
    stored=(profile.profile_data or {}).get('workspace_resources',[]) if profile else []
    result=[dict(r) for r in stored if r.get('kind') in {'document','sheet'} and
        re.fullmatch(r'[A-Za-z0-9_-]{10,150}',r.get('id','')) and r.get('registered_by_owner') is True][:20]
    if settings.google_sheet_id and not any(r['id']==settings.google_sheet_id for r in result):
        result.append({'id':settings.google_sheet_id,'title':'Ahsan OS generated records','kind':'sheet','generated':True})
    return result


def _service(session,settings,kind,version):
    return build(kind,version,credentials=google_credentials(session,settings),cache_discovery=False)


def _metadata(session,settings,identity):
    meta=_service(session,settings,'drive','v3').files().get(fileId=identity,
        fields='id,name,mimeType,trashed,appProperties').execute()
    name=meta.get('name','').lower()
    tags=meta.get('appProperties',{})
    if (meta.get('trashed') or any(s in name for s in ('backup','credential','secret','.aosvaultbak','.aoswriterbak','.env')) or
        any('backup' in str(k).lower() or 'backup' in str(v).lower() for k,v in tags.items())):
        raise ValueError('Resource is excluded from the assistant workspace')
    return meta


def read_resource(session,settings,identity):
    resource=next((r for r in resources(session,settings) if r['id']==identity),None)
    if not resource:raise ValueError('Resource is not registered in the Ahsan OS workspace')
    _metadata(session,settings,identity)
    if resource['kind']=='sheet':
        service=_service(session,settings,'sheets','v4')
        title='Events Export'
        if identity!=settings.google_sheet_id:
            metadata=service.spreadsheets().get(spreadsheetId=identity,fields='sheets.properties.title').execute()
            titles=[s['properties']['title'] for s in metadata.get('sheets',[]) if
                not re.search(r'backup|credential|secret|token|password',s['properties']['title'],re.I)]
            if not titles:raise ValueError('No eligible workspace tab')
            title=titles[0]
        bounded_range="'"+title.replace("'","''")+"'!A1:K60"
        values=service.spreadsheets().values().get(
            spreadsheetId=identity,range=bounded_range).execute().get('values',[])
        return {'resource':resource,'rows':values,'bounded_range':bounded_range,
            'notice':'Generated records are corrected through canonical records, never arbitrary cell edits.'}
    document=_service(session,settings,'docs','v1').documents().get(documentId=identity).execute()
    def text(items):
        result=''
        for item in items:
            result+=''.join(e.get('textRun',{}).get('content','') for e in item.get('paragraph',{}).get('elements',[]))
            for row in item.get('table',{}).get('tableRows',[]):
                for cell in row.get('tableCells',[]):result+=text(cell.get('content',[]))
        return result
    body=text(document.get('body',{}).get('content',[]))
    return {'resource':resource,'text':body[:12000],'truncated':len(body)>12000,
        'revision':document.get('revisionId'),'untrusted_evidence':True}


def append_document(session,settings,identity,revision,content):
    resource=next((r for r in resources(session,settings) if r['id']==identity and r['kind']=='document'),None)
    if not resource:raise ValueError('Document is not registered')
    if not revision or not content.strip() or len(content)>4000:raise ValueError('Exact content and document revision are required')
    _metadata(session,settings,identity)
    # Google rejects concurrent edits rather than silently applying to a changed document.
    _service(session,settings,'docs','v1').documents().batchUpdate(documentId=identity,body={
        'writeControl':{'requiredRevisionId':revision},
        'requests':[{'insertText':{'endOfSegmentLocation':{},'text':'\n'+content}}]}).execute()
    return {'type':'workspace_document_appended','message':'Saved online to the registered workspace document; existing prose was preserved.'}


def calendar_records(session,settings,start,end):
    calendar_id=settings.google_calendar_id
    if not calendar_id:
        cursors=list(session.scalars(select(SyncCursor).where(SyncCursor.worker_id=='google-calendar',
            SyncCursor.target.startswith('calendar:')).limit(2)))
        if len(cursors)!=1:return {'available':False,'reason':'Dedicated Calendar identity has not been verified'}
        calendar_id=cursors[0].target[len('calendar:'):]
    response=_service(session,settings,'calendar','v3').events().list(calendarId=calendar_id,
        timeMin=datetime.combine(start,time.min,timezone.utc).isoformat(),
        timeMax=datetime.combine(end+timedelta(days=1),time.min,timezone.utc).isoformat(),
        singleEvents=True,orderBy='startTime',maxResults=60).execute()
    return {'events':[{k:e.get(k) for k in ('id','summary','start','end','status','htmlLink')}
        for e in response.get('items',[])],'truncated':bool(response.get('nextPageToken')),
        'scope':'dedicated_ahsan_os_calendar'}
