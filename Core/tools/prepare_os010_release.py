"""Build a local reviewable OS-010 bundle; never uploads or starts services."""
import hashlib
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--build',default='os010-controlled-recovery-v4-20261019')
    parser.add_argument('--manifest-name',default='os010-source-20261019.json')
    parser.add_argument('--baseline-directory',type=Path)
    args=parser.parse_args()
    if Path(args.manifest_name).name!=args.manifest_name or not args.manifest_name.endswith('.json'):
        parser.error('Use a JSON filename under docs/monitoring')
    manifest=ROOT/'docs/monitoring'/args.manifest_name
    if manifest.exists():raise ValueError('Keep existing release evidence; choose a new manifest name')
    stage = Path(tempfile.mkdtemp(prefix='ahsan-os010-stage-'))
    for folder in ('ahsan_os', 'alembic'):
        shutil.copytree(ROOT / folder, stage / folder,
            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name in ('Dockerfile', 'requirements.txt', 'pyproject.toml', 'alembic.ini', 'railway.toml',
                 'start_api.sh', 'start_worker.sh', 'start_service.sh', 'vault_actions.py',
                 'web.py', 'conversation_state.py', 'db.py'):
        shutil.copy2(ROOT / name, stage / name)
    command = [sys.executable, '-c',
        "import web,ahsan_os.worker,ahsan_os.services.journals,ahsan_os.services.date_reattribution; from ahsan_os.settings import get_settings; "
        "from ahsan_os.services.conversation_contract import BUILD; "
        "assert get_settings().worker_execution_mode=='observe'; "
        "assert BUILD=="+repr(args.build)]
    result = subprocess.run(command, cwd=stage, capture_output=True, timeout=30,
        env={**os.environ, 'DATABASE_URL': 'sqlite+pysqlite:///:memory:', 'ENVIRONMENT': 'test',
             'WORKER_EXECUTION_MODE': 'observe', 'OPENAI_API_KEY': ''})
    if result.returncode:
        raise RuntimeError('Packaged entrypoints failed isolated import checks')
    paths = sorted(p for p in stage.rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    files = {p.relative_to(stage).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    document = {'build': args.build, 'stage': str(stage),
        'entrypoint_imports_verified_in_isolated_cwd': True, 'production_deployed': False,
        'initial_worker_mode': 'observe', 'files': files}
    if args.baseline_directory:
        if not args.baseline_directory.is_dir():raise ValueError('Baseline directory unavailable')
        document['baseline_files']={p.relative_to(args.baseline_directory).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(args.baseline_directory.rglob('*')) if p.is_file()}
    supporting=['tests/test_backlog_journals_dates.py','docs/assistant-operating-guide.md',
        'docs/monitoring/issues.json','docs/monitoring/backlog-local-release-20261019.md',
        '../Dashboard/lib/chatgpt-workspace.ts','../Dashboard/scripts/test-chatgpt-workspace.mjs']
    document['support_files']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in supporting if (ROOT/name).is_file()}
    manifest.write_text(json.dumps(document, indent=2), encoding='utf-8')
    print(json.dumps({'manifest': str(manifest), 'stage': str(stage), 'file_count': len(files),
        'manifest_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
        'packaged_entrypoints_verified': True, 'production_changes': 0}))


if __name__ == '__main__':
    main()
