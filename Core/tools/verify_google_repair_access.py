"""Read-only provider checks from an encrypted snapshot; never prints credentials or rows."""
import base64
import json
import os
import subprocess
import zlib
from pathlib import Path
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build
import httplib2
from ahsan_os.crypto import decrypt_secret,read_key
from tools.backup_cloud_snapshot import MAGIC,PROJECT,ENVIRONMENT

def main():
    root=Path(__file__).resolve().parents[1]
    snapshot=max((root.parent/'Backups'/'cloud-snapshots').glob('*.aosdb'),key=lambda p:p.stat().st_mtime)
    payload=snapshot.read_bytes()
    assert payload.startswith(MAGIC)
    tables=json.loads(zlib.decompress(decrypt_secret(payload[len(MAGIC):],read_key(root/'data'/'keys'/'backup_encryption.key'))))['tables']
    variables=json.loads(subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'variables','--project',PROJECT,
        '--environment',ENVIRONMENT,'--service','api','--json'],capture_output=True,text=True,check=True).stdout)
    row=next(r for r in tables['integration_credentials'] if r['integration']=='google')
    encrypted=base64.b64decode(row['ciphertext']['value'])
    token=json.loads(decrypt_secret(encrypted,variables['GOOGLE_TOKEN_ENCRYPTION_KEY']))
    credentials=Credentials.from_authorized_user_info(token)
    transport=AuthorizedHttp(credentials,http=httplib2.Http(timeout=20))
    sheet_id=variables.get('GOOGLE_SHEET_ID')
    if not sheet_id:
        from ahsan_os.settings import Settings
        sheet_id=Settings(_env_file=None).google_sheet_id
    result={'credential_has_spreadsheets_scope':credentials.has_scopes(['https://www.googleapis.com/auth/spreadsheets'])}
    for name,version,check in [('sheets','v4',lambda service:service.spreadsheets().get(spreadsheetId=sheet_id,fields='spreadsheetId').execute()),
        ('drive','v3',lambda service:service.files().get(fileId=sheet_id,fields='capabilities(canEdit)').execute())]:
        try:
            response=check(build(name,version,http=transport,cache_discovery=False))
            result[name]={'read_ok':True,**({'can_edit':response.get('capabilities',{}).get('canEdit',False)} if name=='drive' else {})}
        except Exception as error:
            result[name]={'read_ok':False,'category':type(error).__name__,
                'http_status':getattr(getattr(error,'resp',None),'status',None)}
    # Metadata only: never return cell contents, account identities, or protected
    # range editor lists. A successful read is not evidence of write permission.
    try:
        metadata=build('sheets','v4',http=transport,cache_discovery=False).spreadsheets().get(
            spreadsheetId=sheet_id,fields='sheets(properties(title),protectedRanges(requestingUserCanEdit,warningOnly))').execute()
        known={'Events Export','Daily Metrics','Health','Business KPI','Work KPI','CA Studies','Learning','Finance'}
        result['projection_protection']=[{'tab':s['properties']['title'],
            'noneditable_protected_ranges':sum(p.get('requestingUserCanEdit') is False and not p.get('warningOnly',False)
                                               for p in s.get('protectedRanges',[]))}
            for s in metadata.get('sheets',[]) if s['properties']['title'] in known]
    except Exception as error:
        result['projection_protection']={'category':type(error).__name__,
            'http_status':getattr(getattr(error,'resp',None),'status',None)}
    print(json.dumps(result))

if __name__=='__main__':main()
