"""Display a one-use notebook pairing code locally; never print credentials."""
import argparse
from pathlib import Path
import tkinter as tk
import httpx
from host import load


def main(manifest):
    m,state,c,key=load(Path(manifest))
    root=tk.Tk();root.title('Ahsan OS — Obsidian pairing');root.geometry('590x220')
    tk.Label(root,text='In Obsidian: Settings → Ahsan OS Sync → Pair this device.',wraplength=550).pack(pady=15)
    message=tk.StringVar(value='Generate a one-use code when Obsidian is ready. It expires after 10 minutes.')
    tk.Label(root,textvariable=message,wraplength=550).pack(pady=10)
    def generate():
        try:
            r=httpx.post(m['public_url']+'/v1/vault/admin/pair',headers={'Authorization':'Bearer '+c['api']['CORE_SERVICE_SECRET']},timeout=20)
            r.raise_for_status();code=r.json()['code']
            root.clipboard_clear();root.clipboard_append(code)
            message.set('One-use code copied locally. Paste into the masked pairing-code box in Obsidian and click Pair this device. Do not send the code to chat.')
        except Exception:
            message.set('Pairing is unavailable. Existing notes and credentials were not changed.')
    tk.Button(root,text='Generate and copy one-use code',command=generate).pack(pady=10)
    root.mainloop()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--manifest',required=True);a=p.parse_args();main(a.manifest)
