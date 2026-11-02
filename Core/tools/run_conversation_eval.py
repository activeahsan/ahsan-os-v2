"""Provider-free application comparison, not a model-quality benchmark.

Example: python tools/run_conversation_eval.py --baseline <preserved-source>
No settings, secrets, providers or private transcripts are loaded by this runner.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


def source_hashes(root):
    paths=sorted([*(root/'ahsan_os').rglob('*.py'),*root.glob('*.py'),
        root/'requirements.txt',root/'pyproject.toml'])
    return {str(p.relative_to(root)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def fingerprint(root):
    return hashlib.sha256(json.dumps(source_hashes(root),sort_keys=True).encode()).hexdigest()


def run(root,xml_path):
    result=subprocess.run([sys.executable,'-m','pytest',
        'tests/test_conversation_quality.py::test_catalog_outcome','--tb=no',
        '-o','junit_family=xunit1',
        '--junitxml='+str(xml_path)],cwd=root,capture_output=True,text=True)
    if result.returncode not in {0,1} or not xml_path.exists():
        raise RuntimeError('Isolated evaluation did not collect/run; no provider or private output is included')
    document=ET.parse(xml_path)
    cases=[]
    for row in document.iter('testcase'):
        observations={p.attrib['name']:p.attrib['value'] for p in row.findall('properties/property')}
        cases.append({'id':row.attrib['name'].split('[')[-1].rstrip(']'),
            'passed':row.find('failure') is None and row.find('error') is None,
            'skipped':row.find('skipped') is not None,
            'observation':json.loads(observations['observation']) if 'observation' in observations else None})
    if len(cases)!=40:raise RuntimeError('Expected the entire 40-case catalog')
    return {'source_sha256':fingerprint(root),'passed':sum(c['passed'] and not c['skipped'] for c in cases),
        'total':len(cases),'results':cases}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('outputs/conversation-quality-comparison.json'))
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    baseline=args.baseline.resolve()
    if baseline==root or not (baseline/'ahsan_os').is_dir():
        parser.error('Baseline must be a distinct preserved source snapshot')
    # Only the synthetic test harness/catalog are copied, never application files.
    shutil.copy2(root/'tests/test_conversation_quality.py',baseline/'tests/test_conversation_quality.py')
    (baseline/'tests/fixtures').mkdir(exist_ok=True)
    shutil.copy2(root/'tests/fixtures/conversation_quality.json',baseline/'tests/fixtures/conversation_quality.json')
    with tempfile.TemporaryDirectory(prefix='ahsan-quality-eval-') as folder:
        before=run(baseline,Path(folder)/'before.xml')
        after=run(root,Path(folder)/'after.xml')
    old={c['id']:c['passed'] for c in before['results']}
    baseline_hashes=source_hashes(baseline)
    report={'evaluation':'synthetic_ingress_with_scripted_model_decisions','provider_calls':0,
        'model_quality_measured':False,'catalog_sha256':hashlib.sha256(
            (root/'tests/fixtures/conversation_quality.json').read_bytes()).hexdigest(),
        'before':before,'after':after,
        'changed_application_files':[name for name,digest in source_hashes(root).items()
            if baseline_hashes.get(name)!=digest],
        'repaired':[c['id'] for c in after['results'] if c['passed'] and not old[c['id']]],
        'regressions':[c['id'] for c in after['results'] if not c['passed'] and old[c['id']]]}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'before_passed':before['passed'],'after_passed':after['passed'],
        'total':40,'provider_calls':0,'regressions':report['regressions']}))
    if report['regressions'] or after['passed']!=40:raise SystemExit(1)


if __name__=='__main__':main()
