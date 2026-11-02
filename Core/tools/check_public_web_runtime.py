"""Content-free provider diagnostics using existing Railway SSH credentials only."""
import os,subprocess,base64,json,shlex
from tools.rollout_conversation_v4 import PROJECT,ENVIRONMENT

REMOTE='''
from sqlalchemy import select
from ahsan_os.database import engine
from ahsan_os.models import JobRun
from sqlalchemy.orm import Session
import json
with Session(engine) as s:
 rows=s.scalars(select(JobRun).where(JobRun.job_name=='openai_usage').order_by(JobRun.started_at.desc()).limit(15))
 print('AHSAN_DIAG:'+json.dumps([{'status':r.status,'operation':r.detail.get('operation'),'input':r.detail.get('input_tokens'),'output':r.detail.get('output_tokens')} for r in rows]))
'''
if __name__=='__main__':
    encoded=base64.b64encode(REMOTE.encode()).decode()
    command='python -c '+shlex.quote('import base64;exec(base64.b64decode('+repr(encoded)+'))')
    try:
        r=subprocess.run([os.environ['AHSAN_RAILWAY_BIN'],'ssh','--project',PROJECT,'--environment',ENVIRONMENT,'--service','worker',command],
            input='',capture_output=True,encoding='utf-8',timeout=35)
        print(json.dumps({'returncode':r.returncode,'diagnostics':[json.loads(line.split(':',1)[1]) for line in r.stdout.splitlines() if line.startswith('AHSAN_DIAG:')],
            'existing_ssh_available':bool('AHSAN_DIAG:' in r.stdout)}))
    except Exception as error:print(json.dumps({'diagnostics_unavailable':type(error).__name__}))
