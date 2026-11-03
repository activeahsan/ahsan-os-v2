"""Create/reuse an encrypted health-only credential. Display only on the local PC."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Core'))
from host import load

def prepare(path):
    from ahsan_os.crypto import encrypt_secret
    from ahsan_os.settings import Settings
    manifest,state,config,key=load(path)
    token=config['api'].get('HEALTHYSYNC_INGEST_SECRET')
    if not token:
        destination=Path(manifest['config_ciphertext'])
        backup=state/'before-healthysync-runtime-config.bin'
        if backup.exists():raise ValueError('Existing setup attempt requires inspection')
        shutil.copy2(destination,backup)
        token=secrets.token_urlsafe(32)
        for role in ('api','worker'):
            config[role]['HEALTHYSYNC_INGEST_SECRET']=token
            previous=os.environ.copy()
            try:
                os.environ.update(config[role]);Settings(_env_file=None).validate_for_cloud()
            finally:os.environ.clear();os.environ.update(previous)
        temporary=destination.with_suffix('.tmp')
        temporary.write_bytes(encrypt_secret(json.dumps(config).encode(),key));temporary.replace(destination)
    return manifest['public_url'],token

def show(path):
    import tkinter as tk
    url,token=prepare(path)
    window=tk.Tk();window.title('Ahsan OS — HealthySync phone setup');window.geometry('650x675')
    tk.Label(window,text='HealthySync → Settings → Custom backend',font=('Segoe UI',14)).pack(pady=12)
    tk.Label(window,text='Do not enable hosted storage. Select your own server first.').pack()
    tk.Label(window,text='Backend URL (base address, no extra path):').pack(pady=(14,4))
    address=tk.Entry(window,width=72);address.insert(0,url);address.config(state='readonly');address.pack()
    tk.Label(window,text='Health-only auth token — scan this QR with iPhone Code Scanner,\ncopy its text and paste into HealthySync’s auth token field.').pack(pady=10)
    try:
        import qrcode
        from PIL import ImageTk
        photo=ImageTk.PhotoImage(qrcode.make(token).resize((290,290)))
        tk.Label(window,image=photo).pack()
    except ImportError:
        tk.Label(window,text='Optional QR display needs qrcode and Pillow; use the copy button below.').pack(pady=40)
    field=tk.Entry(window,show='●',width=65);field.insert(0,token);field.config(state='readonly');field.pack(pady=8)
    tk.Button(window,text='Copy health-only token on this PC',command=lambda:(window.clipboard_clear(),window.clipboard_append(token))).pack()
    tk.Label(window,text='Approve only the Health categories you want, then sync the last 24 hours.\nExisting privacy exclusions remain: no GPS routes, waveforms or sensitive metadata.\nNo tokens or this QR in chat. Backfill: keep the phone unlocked.',wraplength=610).pack(pady=12)
    tk.Button(window,text='Close setup window',command=window.destroy).pack()
    window.mainloop()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',type=Path,required=True);p.add_argument('--prepare-only',action='store_true');a=p.parse_args()
    try:
        if a.prepare_only:prepare(a.manifest);print(json.dumps({'health_only_credential_prepared':True,'personal_records_written':False}))
        else:show(a.manifest)
    except Exception as exc:
        if a.prepare_only:print(json.dumps({'ok':False,'category':type(exc).__name__}))
        raise SystemExit(1) from None
