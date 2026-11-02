"""Fingerprint a local follow-on review package. No deployment or secrets."""
import hashlib,json,argparse
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--runtime-manifest',default='backlog-personal-source-20261019.json')
    parser.add_argument('--review-manifest',default='backlog-personal-review-20261019.json')
    parser.add_argument('--expected-build',default='backlog-personal-modules-v4-20261019')
    args=parser.parse_args()
    if any(Path(name).name!=name or not name.endswith('.json') for name in (args.runtime_manifest,args.review_manifest)):
        raise ValueError('Use JSON filenames under docs/monitoring')
    manifest=ROOT/'docs/monitoring'/args.runtime_manifest
    data=json.loads(manifest.read_text(encoding='utf-8'))
    if data['build']!=args.expected_build:raise ValueError('Wrong candidate')
    stage=Path(data['stage'])
    if any(hashlib.sha256((stage/path).read_bytes()).hexdigest()!=digest for path,digest in data['files'].items()):
        raise ValueError('Staged runtime changed')
    files=['tests/test_backlog_personal_modules.py','tests/test_typed_creation_hint.py',
        'docs/assistant-operating-guide.md','docs/monitoring/issues.json',
        'docs/monitoring/backlog-finish-local-20261019.md',
        '../Dashboard/lib/chatgpt-workspace.ts','../Dashboard/components/command-center/views.tsx',
        '../Dashboard/components/command-center/personal-workspaces.tsx',
        '../Dashboard/app/api/workspace/[operation]/route.ts',
        '../Dashboard/app/api/journal-attachments/[id]/route.ts',
        '../Dashboard/scripts/test-chatgpt-workspace.mjs','../Dashboard/scripts/test-personal-workspaces.mjs']
    files += [p for p in ('tests/test_interpretation_usage_before_parse.py',
        'docs/monitoring/backlog-reliability-followon-20261019.md') if (ROOT/p).is_file()]
    result={'build':data['build'],'runtime_manifest_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest(),
        'runtime_files':len(data['files']),'production_deployed':False,
        'migration_from':'0013_time_policy','migration_to':'0014_journal_attachments',
        'migration_effect':'add one empty encrypted-attachment table and indexes; no historical rewrite',
        'initial_worker_mode':'observe','normal_processing_approved':False,'personal_repairs_applied':False,
        'source_hashes':{p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in files}}
    target=ROOT/'docs/monitoring'/args.review_manifest
    with target.open('x',encoding='utf-8') as output:json.dump(result,output,indent=2)
    print(json.dumps({'review_manifest':str(target),'review_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),
        'runtime_files':len(data['files']),'support_files':len(files),'deployed':False}))


if __name__=='__main__':main()
