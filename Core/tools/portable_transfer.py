"""Portable snapshots: no account authentication, service startup or deletion."""
from pathlib import Path
import argparse,base64,hashlib,io,json,os,re,sqlite3,sys,tempfile,zipfile
from datetime import datetime,timezone

MAGIC=b'AHSAN-PORTABLE-STATE-1\0'
SKIP={'.git','.venv','venv','node_modules','__pycache__','.pytest_cache','.next','.sites-runtime',
      '.wrangler','.vinext','.cache','dist','Snapshots'}
PRIVATE_NAMES={'.env','.dev.vars','.npmrc','auth.json','credentials.json'}

def private_path(relative):
    p=Path(relative);parts=p.parts
    return str(relative).replace('\\','/').startswith('Reference/Protected-Originals/') or p.name in PRIVATE_NAMES or (p.name.startswith('.env.') and p.name!='.env.example') or \
        ('Core' in parts and 'data' in parts) or '.obsidian' in parts or p.suffix.lower() in {'.key','.pem','.p12','.pfx','.sqlite3','.sqlite','.db'}

def files(root):
    root=Path(root).resolve()
    for parent,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=[d for d in dirs if d not in SKIP and not (Path(parent)/d).is_symlink()]
        for name in names:
            p=Path(parent)/name
            if p.is_symlink() or not p.resolve().is_relative_to(root):continue
            if p.suffix in {'.pyc','.tsbuildinfo'} or name.endswith(('-wal','-shm')):continue
            yield p,p.relative_to(root).as_posix()

def sha(data):return hashlib.sha256(data).hexdigest()

def stable_bytes(path):
    """SQLite WAL-safe backup; never copy an open database as ordinary bytes."""
    path=Path(path)
    if path.suffix.lower() not in {'.db','.sqlite','.sqlite3'}:return path.read_bytes()
    with tempfile.TemporaryDirectory(prefix='ahsan-portable-db-') as temp:
        target=Path(temp)/'snapshot.sqlite3'
        source=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
        dest=sqlite3.connect(target)
        try:
            source.backup(dest)
            if dest.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Database backup integrity check failed')
        finally:dest.close();source.close()
        return target.read_bytes()

def encrypt_state(entries,key):
    from nacl.secret import SecretBox
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
        for path,data in sorted(entries.items()):z.writestr(path,data)
    plain=output.getvalue()
    sealed=MAGIC+bytes(SecretBox(key).encrypt(plain))
    if decrypt_state(sealed,key)!=entries:raise ValueError('Encrypted state verification failed')
    return sealed

def decrypt_state(payload,key):
    from nacl.secret import SecretBox
    if not payload.startswith(MAGIC):raise ValueError('Unsupported recovery format')
    plain=SecretBox(key).decrypt(payload[len(MAGIC):])
    result={}
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        for info in z.infolist():
            path=info.filename;parts=Path(path).parts
            if '\\' in path or ':' in path or path.startswith('/') or '..' in parts:raise ValueError('Unsafe archive path')
            if info.file_size>256*1024*1024:raise ValueError('Oversized recovery entry')
            result[path]=z.read(info)
    return result

def read_key(path):
    key=base64.urlsafe_b64decode(Path(path).read_text(encoding='utf-8').strip())
    if len(key)!=32:raise ValueError('Invalid recovery key')
    return key

def update_integrity(root,protected_paths=()):
    records=[]
    for path,relative in files(root):
        if relative=='MANIFEST.json' or private_path(relative) or relative in protected_paths:continue
        data=path.read_bytes();records.append({'path':relative,'bytes':len(data),'sha256':sha(data)})
    manifest={'format':1,'created_at_utc':datetime.now(timezone.utc).isoformat(),'files':records}
    (root/'MANIFEST.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    return manifest

def verify(root):
    manifest=json.loads((root/'MANIFEST.json').read_text(encoding='utf-8'))
    for item in manifest['files']:
        p=(root/item['path']).resolve()
        if not p.is_relative_to(root.resolve()) or not p.is_file() or sha(p.read_bytes())!=item['sha256']:
            raise ValueError('Package verification failed')
    return len(manifest['files'])

def unlock(root,keyfile):
    entries=decrypt_state((root/'Protected/Private-State.aossecure').read_bytes(),read_key(keyfile))
    # Verify ALL destinations before restoring ANY; no overwrite or path escape.
    for name,data in entries.items():
        p=(root/name).resolve()
        if not p.is_relative_to(root.resolve()):raise ValueError('Unsafe restore path')
        if p.exists() and p.read_bytes()!=data:raise ValueError('Existing local data differs; ask Codex to reconcile first')
    for name,data in entries.items():
        p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
    return {'restored_files':len(entries),'services_started':False,
        'warning':'Secrets are now local plaintext. Save a protected snapshot before carrying changes; never upload these restored files.'}

def save(root,keyfile):
    key=read_key(keyfile)
    secret_file=root/'Protected/Private-State.aossecure'
    entries=decrypt_state(secret_file.read_bytes(),key)
    for p,relative in files(root):
        if private_path(relative) or relative in entries:entries[relative]=stable_bytes(p)
    known=[]
    for name,data in entries.items():
        if Path(name).name in {'.env','.dev.vars'}:
            for line in data.decode('utf-8',errors='ignore').splitlines():
                if '=' not in line:continue
                field,value=line.split('=',1);value=value.strip().strip('\"\'')
                if re.search('SECRET|TOKEN|KEY|PASSWORD',field,re.I) and len(value)>=24:known.append(value)
    refresh_visible_chats(root,known)
    # A newly added hard-coded credential must not enter an ordinary snapshot.
    generic=re.compile(rb'\b(?:\d{6,15}:[A-Za-z0-9_-]{25,}|sk-[A-Za-z0-9_-]{20,}|GOCSPX-[A-Za-z0-9_-]{15,}|gh[pousr]_[A-Za-z0-9]{25,})\b')
    for p,relative in files(root):
        if relative in entries or relative=='Protected/Private-State.aossecure':continue
        if p.suffix.lower() in {'.py','.js','.ts','.tsx','.json','.md','.toml','.yaml','.yml','.txt','.ps1','.cmd'}:
            data=p.read_bytes()
            if generic.search(data) or any(s.encode() in data for s in known):entries[relative]=data
    payload=encrypt_state(entries,key)
    staging=secret_file.with_suffix('.verified-new')
    staging.write_bytes(payload)
    if decrypt_state(staging.read_bytes(),key)!=entries:raise ValueError('State verification failed')
    os.replace(staging,secret_file)
    update_integrity(root,set(entries))
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    destination=root/'Snapshots'/('AhsanOS-'+stamp+'.zip')
    destination.parent.mkdir(exist_ok=True)
    if destination.exists():raise ValueError('Snapshot already exists; existing copy preserved')
    with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED) as z:
        for p,relative in files(root):
            if not private_path(relative) and relative not in entries:z.write(p,relative)
    manifest=json.loads((root/'MANIFEST.json').read_text())
    with zipfile.ZipFile(destination) as z:
        for item in manifest['files']:
            if sha(z.read(item['path']))!=item['sha256']:raise ValueError('Snapshot checksum mismatch')
    checksum=sha(destination.read_bytes())
    destination.with_suffix('.sha256').write_text(checksum+'\n',encoding='ascii')
    return {'verified_snapshot':str(destination),'sha256':checksum,'old_snapshots_deleted':False}

def refresh_visible_chats(root,known):
    """Append current-machine local chats to the archive; never copy reasoning."""
    history=root/'History';history.mkdir(exist_ok=True)
    identifiers=set()
    for p in history.glob('*.json'):
        try:
            value=json.loads(p.read_text(encoding='utf-8'))
            if value.get('thread_id'):identifiers.add(value['thread_id'])
        except (OSError,ValueError):pass
    match=str(root.resolve()).lower()
    count=0
    for source in [Path.home()/'.codex/sessions',Path.home()/'.codex/archived_sessions']:
        for p in source.rglob('*.jsonl'):
            try:
                with p.open(encoding='utf-8') as handle:metadata=json.loads(next(handle)).get('payload',{})
                identifier=metadata.get('id') or metadata.get('session_id')
                if identifier not in identifiers and not str(metadata.get('cwd','')).lower().startswith(match):continue
                messages=[]
                for line in p.open(encoding='utf-8'):
                    try:record=json.loads(line)
                    except ValueError:continue
                    item=record.get('payload',{})
                    if record.get('type')!='response_item' or item.get('type')!='message' or item.get('role') not in ['user','assistant']:continue
                    if item.get('role')=='assistant' and item.get('phase') not in [None,'final','commentary']:continue
                    text='\n'.join(x.get('text','') for x in item.get('content',[]) if x.get('type') in ['input_text','output_text'])
                    text=re.sub(r'<environment_context>.*?</environment_context>','',text,flags=re.S)
                    for secret in known:text=text.replace(secret,'[REDACTED CREDENTIAL]')
                    text=re.sub(r'\b(?:\d{6,15}:[A-Za-z0-9_-]{25,}|sk-[A-Za-z0-9_-]{20,}|GOCSPX-[A-Za-z0-9_-]{15,}|gh[pousr]_[A-Za-z0-9]{25,})\b','[REDACTED CREDENTIAL]',text)
                    if text.strip():messages.append({'role':item['role'],'timestamp':record.get('timestamp'),'text':text})
                (history/(identifier+'.json')).write_text(json.dumps({'thread_id':identifier,'coverage':'Visible locally stored text only','messages':messages},indent=2,ensure_ascii=False),encoding='utf-8')
                (history/(identifier+'.md')).write_text('# Visible chat archive — '+identifier+'\n\nReference only.\n\n'+'\n\n'.join('## '+m['role']+' · '+str(m['timestamp'])+'\n\n'+m['text'] for m in messages),encoding='utf-8')
                count+=1
            except (OSError,ValueError,StopIteration):continue
    return count

def main():
    parser=argparse.ArgumentParser();parser.add_argument('operation',choices=['verify','unlock','save']);parser.add_argument('--key-file',type=Path)
    args=parser.parse_args();root=Path(__file__).resolve().parents[1]
    if args.operation=='verify':result={'verified_files':verify(root)}
    else:
        keyfile=args.key_file or Path(input('Path to the separate recovery key file (do not paste its contents): ').strip().strip('"'))
        result=unlock(root,keyfile) if args.operation=='unlock' else save(root,keyfile)
    print(json.dumps(result))

if __name__=='__main__':
    try:main()
    except Exception as error:
        print(json.dumps({'failed':True,'category':type(error).__name__,'original_files_preserved':True}));sys.exit(1)
