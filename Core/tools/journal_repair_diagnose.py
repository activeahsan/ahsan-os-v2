"""Read-only production inspection plus isolated replay; never confirms a live action."""
import json,traceback
from tools.accountability_health_release import remote

CODE='''
import json,traceback,copy,hashlib
from datetime import timedelta
from sqlalchemy import create_engine,select,text,func
from sqlalchemy.orm import Session
from ahsan_os.database import SessionLocal,Base
from ahsan_os import models,vault_models
from ahsan_os.models import CoachAction,Profile,PrivateMemoryDocument,utc_now
from ahsan_os.vault_models import CloudVault
from ahsan_os.settings import get_settings
from ahsan_os.services import chatgpt_gateway as g,journals as j,private_memory as pm
from ahsan_os.services.permissions import policy_fingerprint
s=get_settings();out={};mem=create_engine('sqlite+pysqlite:///:memory:');Base.metadata.create_all(mem)
def values(row):return {c.name:copy.deepcopy(getattr(row,c.name)) for c in row.__table__.columns}
with SessionLocal() as live:
 live.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
 live.execute(text("SET LOCAL statement_timeout='20s'"));live.execute(text("SET LOCAL lock_timeout='3s'"))
 row=live.get(CoachAction,'76c191e6-52c2-46d7-910c-6b4aa68cffe0');assert row and row.user_id==s.user_id
 payload=g.unpack(row.proposal['ciphertext'],s);params=payload['items'][0]['parameters']
 out['original']={'state':row.status,'expired':str(row.proposal['expires_at'])<utc_now().isoformat(),'operation':payload['items'][0]['operation'],
  'created_at':str(row.created_at),'expires_at':row.proposal['expires_at'],'fingerprint_matches_payload':g.canonical_hash({'items':payload['items']})==row.proposal['fingerprint'],
  'policy_matches':row.proposal['policy_fingerprint']==policy_fingerprint(live,s),
  'component_integrity':{k:{'characters':len(params[k]),'sha256':hashlib.sha256(params[k].encode()).hexdigest()} for k in ('text','approved_summary')},
  'registered_journals':live.scalar(select(func.count()).select_from(CoachAction).where(CoachAction.user_id==s.user_id,CoachAction.action_type=='journal_record'))}
 out['comparisons']=[{'id':identity,'state':live.get(CoachAction,identity).status} for identity in ('470a4c92-d0d3-4005-9d37-35b0326d177d','23abe359-e51e-4eb8-89a1-9e315b5c4395')]
 out['legacy']=[]
 for identity in ('confirmed-save:0ab1c2a33461ff2b3496e265a5462c90','confirmed-save:db59e9d288f738f4802a17042056b975','confirmed-save:85e0ad6b578982927c5ce24ee1f7f6af'):
  doc=live.scalar(select(PrivateMemoryDocument).where(PrivateMemoryDocument.user_id==s.user_id,PrivateMemoryDocument.document_id==identity))
  if not doc:out['legacy'].append({'id':identity,'present':False});continue
  content=pm._decrypt(doc,s)
  legacy_read={}
  try:
   actual=j.read_legacy(live,s,identity)
   legacy_read={'full_reader_matches':actual['content']==content,'reader_revision':actual['revision'],'storage_kind':actual.get('storage_kind')}
  except Exception as e:legacy_read={'reader_error':type(e).__name__}
  out['legacy'].append({'id':identity,'present':True,'source':doc.source,'type':doc.document_type,'revision':doc.revision,**legacy_read,
   'characters':len(content),'checksum_matches':hashlib.sha256(content.encode()).hexdigest()==doc.checksum,'privacy_class':doc.privacy_class,'deleted':bool(doc.deleted_at)})
 with Session(mem,autoflush=False,expire_on_commit=False) as isolated:
  profile=live.get(Profile,s.user_id)
  if profile:isolated.add(Profile(**values(profile)))
  vault=live.scalar(select(CloudVault).where(CloudVault.user_id==s.user_id))
  if vault:isolated.add(CloudVault(**values(vault)))
  clone=values(row);clone['proposal']={**clone['proposal'],'expires_at':(utc_now()+timedelta(minutes=10)).isoformat()}
  isolated.add(CoachAction(**clone));isolated.commit()
  try:
   result=g.confirm(isolated,s,row.action_id,row.proposal['fingerprint']);isolated.commit()
   journal=result['result']['results'][0]['journal_id']
   original=j.read(isolated,s,journal);summary=j.read(isolated,s,journal,'summary')
   retry=g.confirm(isolated,s,row.action_id,row.proposal['fingerprint'])
   words={word:j.validate_save(s,{'on':'2026-10-20','text':'I reflected on '+word+' without graphic description.'})['text'].endswith('without graphic description.') for word in ('porn','pornography','pornographic')}
   out['isolated_confirmation']={'succeeded':True,'original_exact':original['content']==params['text'],
     'summary_exact':summary['content']==params['approved_summary'],'on':original['journal_date'],
     'original_revision':original['revision'],'summary_revision':summary['revision'],
     'retry_same_journal':retry['result']['results'][0]['journal_id']==journal,'wording_validation':words,
     'isolated_only':True}
  except Exception as e:
   out['isolated_confirmation']={'succeeded':False,'exception':type(e).__name__,
    'safe_key':e.args[0] if isinstance(e,KeyError) and e.args[0] in {'ciphertext','receipt','documents'} else None,
    'trace':[{'module':v.filename.rsplit('/',1)[-1],'function':v.name,'line':v.lineno} for v in traceback.extract_tb(e.__traceback__)]}
  finally:isolated.rollback()
 out['production_writes']=0;out['local_replay_only_expiry_extended']=True
mem.dispose();print('AHSAN_SAFE:'+json.dumps(out))
'''
if __name__=='__main__':
    try:print(json.dumps(remote(CODE)))
    except Exception as e:print(json.dumps({'failed':True,'category':type(e).__name__}));raise SystemExit(1) from None
