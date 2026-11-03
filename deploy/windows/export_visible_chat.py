"""Local visible-message export; never copies hidden reasoning or app credentials.

Reads a selected session only. App-owned history remains untouched. Optional
zstandard is required only for compressed sessions, not for running Core.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import hashlib
import io
import json
from pathlib import Path


def export(source,destination,title):
    if destination.exists():raise ValueError('Refusing to replace an existing chat export')
    counts={'user':0,'assistant':0};malformed=0
    with ExitStack() as stack:
        raw=stack.enter_context(source.open('rb'))
        if source.suffix=='.zst':
            import zstandard
            stream=stack.enter_context(zstandard.ZstdDecompressor().stream_reader(raw))
        else:stream=raw
        text=io.TextIOWrapper(stream,encoding='utf-8')
        out=stack.enter_context(destination.open('x',encoding='utf-8'))
        out.write('# '+title+'\n\nAvailable local visible-message snapshot. App history remains in the app. '
            'This export excludes hidden reasoning, system/developer messages and tool output. '
            'It does not claim to recover missing or cloud-only history.\n\n')
        for line in text:
            try:entry=json.loads(line)
            except (ValueError,UnicodeError):malformed+=1;continue
            if entry.get('type')!='response_item':continue
            item=entry.get('payload') or {};role=item.get('role')
            if item.get('type')!='message' or role not in counts or item.get('channel')=='analysis':continue
            if role=='assistant' and item.get('channel') not in (None,'final','commentary'):continue
            pieces=[p['text'] for p in item.get('content',[]) if p.get('type') in ('input_text','output_text','text') and isinstance(p.get('text'),str)]
            if not pieces:continue
            out.write('## '+role.title()+' — '+str(entry.get('timestamp',''))+'\n\n'+'\n\n'.join(pieces)+'\n\n')
            counts[role]+=1
        out.write('\nSnapshot exported '+datetime.now(timezone.utc).isoformat()+'. Later messages are not automatically appended.\n')
    with destination.open('rb') as saved:digest=hashlib.file_digest(saved,'sha256').hexdigest()
    return {'path':str(destination),'visible_messages':counts,'malformed_or_incomplete_lines':malformed,'sha256':digest}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',required=True,type=Path);p.add_argument('--destination',required=True,type=Path)
    p.add_argument('--title',required=True);a=p.parse_args()
    print(json.dumps(export(a.source,a.destination,a.title)))
