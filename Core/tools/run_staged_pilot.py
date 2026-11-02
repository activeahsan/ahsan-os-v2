"""Explicit approved experiment over temporary SSH; no deployments or DB schema edits."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zlib
import uuid
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

ROOT=Path(__file__).resolve().parents[1]
PROJECT='b1490178-c544-4955-870f-dc25288bf7ca'
ENVIRONMENT='365c88c6-5a8a-4ca0-a4ed-0790136595dd'


def command(args,input_data=None,**kw):
    process=subprocess.Popen(args,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.PIPE,text=True,**kw)
    try:
        out,err=process.communicate(input_data,timeout=1200)
    except subprocess.TimeoutExpired:
        if os.name=='nt':subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],capture_output=True)
        else:process.kill()
        process.communicate()
        raise RuntimeError('Bounded pilot SSH timeout; inspect reservations before retry')
    if process.returncode:
        if 'keys' in args:
            raise RuntimeError('Pilot key operation failed: '+err[-500:])
        raise RuntimeError('Pilot transport returned failure')
    return out


def main():
    p=argparse.ArgumentParser();p.add_argument('--live',action='store_true');p.add_argument('--stage',choices=['initial','diagnostic','output-cap','connector'],default='initial');args=p.parse_args()
    railway=os.environ['AHSAN_RAILWAY_BIN']
    if not args.live:raise ValueError('Explicit --live required for approved paid experiment')
    source=(ROOT/('tools/cloud_connector_acceptance.py' if args.stage=='connector' else 'tools/staged_pilot_evaluation.py')).read_bytes()
    if args.stage=='diagnostic':
        source=b"import os\nos.environ['AOS_PILOT_CASES']='natural_unscheduled_batch,compound_journal'\n"+source
    if args.stage=='output-cap':
        source=b"import os\nos.environ['AOS_PILOT_CASES']='compound_output_cap'\n"+source
    compiled=compile(source,'staged_pilot_evaluation.py','exec')
    report=ROOT/('docs/monitoring/staged-pilot-20261017-'+('results' if args.stage=='initial' else args.stage)+'.json')
    if report.exists():raise ValueError('Existing experiment results preserved; review before another run')
    with tempfile.TemporaryDirectory(prefix='aos-evaluation-access-') as tmp:
        identity=Path.home()/'.ssh'/('id_ed25519_ahsan_pilot_'+uuid.uuid4().hex)
        key=Ed25519PrivateKey.generate()
        identity.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.OpenSSH,serialization.NoEncryption()))
        public=identity.with_suffix('.pub')
        public.write_bytes(key.public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH))
        if os.name=='nt':subprocess.run(['icacls',str(identity),'/inheritance:r','/grant:r',os.getlogin()+':F'],capture_output=True,check=True)
        fingerprint=subprocess.run(['ssh-keygen','-lf',str(public)],capture_output=True,text=True,check=True).stdout.split()[1]
        try:
            command([railway,'ssh','keys','add','--key',str(public),'--name','Ahsan approved isolated model evaluation'],input_data='y\n')
            print(json.dumps({'temporary_evaluation_access':True}),flush=True)
            code=base64.b64encode(zlib.compress(source)).decode()
            remote="python -u -c 'import base64,zlib;exec(compile(zlib.decompress(base64.b64decode(\""+code+"\")),\"staged_pilot_evaluation.py\",\"exec\"))'"
            output=command([railway,'ssh','--project',PROJECT,'--environment',ENVIRONMENT,'--service','worker','--identity-file',str(identity),remote])
            cases=[json.loads(l.split(':',1)[1]) for l in output.splitlines() if l.startswith('AOS_CASE:')]
            finals=[json.loads(l.split(':',1)[1]) for l in output.splitlines() if l.startswith('AOS_FINAL:')]
            if not finals:raise RuntimeError('Pilot produced no verified summary; inspect shared reservations')
            data={**finals[-1],'results':cases,'harness_sha256':hashlib.sha256(source).hexdigest()}
            report.write_text(json.dumps(data,indent=2,ensure_ascii=False),encoding='utf8')
            print(json.dumps({k:data[k] for k in ('experiment','model','cases','passed','usage','shared_month_before_usd','shared_month_after_usd')}),flush=True)
        finally:
            # Registration may have succeeded even if its client failed.
            keys=command([railway,'ssh','keys','list'])
            if fingerprint in keys:
                command([railway,'ssh','keys','remove',fingerprint],input_data='y\n')
            verified=command([railway,'ssh','keys','list'])
            if fingerprint in verified:raise RuntimeError('Temporary evaluation access removal requires attention')
            identity.unlink(missing_ok=True);public.unlink(missing_ok=True)
            print(json.dumps({'temporary_evaluation_access_removed':True}),flush=True)


if __name__=='__main__':
    try:main()
    except Exception as e:
        print(json.dumps({'pilot_incomplete':True,'category':type(e).__name__,'detail':str(e) if isinstance(e,RuntimeError) else 'Inspect local setup'}));raise SystemExit(1)
