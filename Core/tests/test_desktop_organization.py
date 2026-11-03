import importlib.util
import json
from pathlib import Path


def helper(name):
    path=Path(__file__).resolve().parents[2]/'deploy/windows'/name
    spec=importlib.util.spec_from_file_location(name.replace('.','_'),path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_chat_export_excludes_hidden_and_tool_messages(tmp_path):
    source=tmp_path/'synthetic.jsonl';destination=tmp_path/'visible.md'
    rows=[{'type':'response_item','payload':{'type':'message','role':role,'channel':channel,
        'content':[{'type':'output_text','text':text}]}} for role,channel,text in
        [('user',None,'Synthetic owner request'),('assistant','analysis','synthetic hidden reasoning'),
         ('developer',None,'synthetic system instruction'),('assistant','final','Visible response')]]
    source.write_text('\n'.join(map(json.dumps,rows)))
    result=helper('export_visible_chat.py').export(source,destination,'Synthetic chat')
    text=destination.read_text()
    assert 'Synthetic owner request' in text and 'Visible response' in text
    assert 'synthetic hidden reasoning' not in text and 'synthetic system instruction' not in text
    assert result['visible_messages']=={'user':1,'assistant':1}


def test_path_rebinding_changes_only_exact_directory_prefixes():
    values={'path':r'C:\Old\Runtime\data','other':r'C:\Old\Runtime2\data',
        'token':'synthetic-token','effective_at':'2026-11-03T12:08:50+00:00','enabled':True}
    result=helper('relocate_runtime_paths.py').rewrite_paths(values,[(r'C:\Old\Runtime',r'F:\Ahsan OS\Private')])
    assert result['path']==r'F:\Ahsan OS\Private\data'
    assert all(result[k]==values[k] for k in ('other','token','effective_at','enabled'))
