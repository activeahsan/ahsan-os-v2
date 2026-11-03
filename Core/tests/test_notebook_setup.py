import importlib.util
import json
from pathlib import Path
import pytest


def test_clean_notebook_preserves_old_registration_and_never_imports_private_tree(tmp_path):
    script=Path(__file__).resolve().parents[2]/'deploy/windows/prepare_notebook.py'
    spec=importlib.util.spec_from_file_location('notebook_setup',script);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    appdata=tmp_path/'appdata';state=appdata/'obsidian/obsidian.json';state.parent.mkdir(parents=True)
    old={'vaults':{'old':{'path':'old-vault','open':True}}};state.write_text(json.dumps(old))
    root=tmp_path/'Notes';safety=tmp_path/'safety'
    source=Path(__file__).resolve().parents[1]/'integrations/obsidian-sync'
    result=module.prepare(root,appdata,source,safety)
    assert not result['existing_notes_changed'] and result['pairing_required']
    assert json.loads(state.read_text())['vaults']['old']=={**old['vaults']['old'],'open':False}
    assert json.loads((safety/'obsidian-before-notebook.json').read_text())==old
    assert not list(root.glob('*.md'))
    with pytest.raises(ValueError,match='empty'):module.prepare(root,appdata,source,safety)
