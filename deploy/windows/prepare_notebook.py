"""Install code-only Obsidian connector into a dedicated clean notebook.

Existing notebooks, device secrets and sync state are never imported or removed.
Registering a new vault preserves a protected copy of Obsidian's previous map.
No personal documents are exported; the scoped plugin downloads after pairing.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from datetime import datetime, timezone


def prepare(root, appdata, source, safety):
    root, appdata, source, safety = map(Path, (root, appdata, source, safety))
    if root.exists() and any(root.iterdir()):
        raise ValueError('Destination must be empty; preserve/reconcile existing files separately')
    root.mkdir(parents=True, exist_ok=True)
    plugin = root/'.obsidian/plugins/ahsan-os-sync'
    plugin.mkdir(parents=True)
    for name in ('main.js', 'manifest.json', 'styles.css'):
        shutil.copy2(source/name, plugin/name)
    (root/'.obsidian/community-plugins.json').write_text(json.dumps(['ahsan-os-sync']), encoding='utf-8')
    (root/'.obsidian/app.json').write_text(json.dumps({'legacyEditor':False}), encoding='utf-8')
    state = appdata/'obsidian/obsidian.json'
    prior = json.loads(state.read_text(encoding='utf-8')) if state.exists() else {}
    safety.mkdir(parents=True, exist_ok=True)
    if state.exists():shutil.copy2(state, safety/'obsidian-before-notebook.json')
    # Preserve registrations, but do not reopen the broad legacy private tree.
    for entry in prior.setdefault('vaults', {}).values():entry['open']=False
    prior['vaults'][hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]] = {
        'path':str(root.resolve()), 'ts':int(datetime.now(timezone.utc).timestamp()*1000), 'open':True}
    state.parent.mkdir(parents=True,exist_ok=True)
    temporary=state.with_suffix('.tmp')
    temporary.write_text(json.dumps(prior),encoding='utf-8')
    os.replace(temporary,state)
    return {'notebook':str(root),'plugin_installed':True,'existing_notes_changed':False,'pairing_required':True}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--safety',required=True)
    a=p.parse_args()
    print(json.dumps(prepare(a.root,os.environ['APPDATA'],Path(__file__).resolve().parents[2]/'Core/integrations/obsidian-sync',a.safety)))
