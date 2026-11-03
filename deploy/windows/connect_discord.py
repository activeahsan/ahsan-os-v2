"""User-operated masked token entry; authenticate then encrypt outside Git.

Never accepts credentials on the command line, prints them, or starts delivery.
"""
import argparse
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox

sys.path.insert(0,str(Path(__file__).parent))


def verify_token(token,application_id):
    import httpx
    if len(token)<40 or len(token)>256 or any(c.isspace() for c in token):
        raise ValueError('Enter the bot token, not a password or client secret.')
    with httpx.Client(base_url='https://discord.com/api/v10',
                      headers={'Authorization':'Bot '+token},timeout=20) as client:
        bot=client.get('/users/@me');bot.raise_for_status();bot=bot.json()
        app=client.get('/oauth2/applications/@me');app.raise_for_status();app=app.json()
    if not bot.get('bot') or app.get('id')!=application_id or bot.get('id')!=application_id:
        raise ValueError('Token does not belong to the selected Ahsan OS bot.')
    if app.get('team') or not (app.get('owner') or {}).get('id'):
        raise ValueError('Personal application ownership must be established before connecting.')
    return {'DISCORD_BOT_TOKEN':token,'DISCORD_APPLICATION_ID':application_id,
            'DISCORD_OWNER_ID':app['owner']['id']}


def main(manifest_path,application_id):
    from host import load
    from ahsan_os.crypto import encrypt_secret
    manifest,state,config,key=load(manifest_path)
    window=tk.Tk();window.title('Ahsan OS — Secure Discord connection')
    window.geometry('590x260');window.resizable(False,False)
    tk.Label(window,text='Paste the NEW Ahsan OS bot token below.',font=('Segoe UI',12)).pack(pady=(20,8))
    tk.Label(window,text='Stored encrypted on this PC. Not sent to ChatGPT or GitHub.').pack()
    entry=tk.Entry(window,show='●',width=64,font=('Segoe UI',11));entry.pack(pady=16);entry.focus_set()
    status=tk.StringVar(value='The bot token is checked only against the official Discord API.')
    tk.Label(window,textvariable=status,wraplength=550).pack(pady=5)
    def save():
        token=entry.get().strip()
        entry.delete(0,tk.END);button.config(state='disabled');status.set('Checking bot identity…');window.update()
        try:
            values=verify_token(token,application_id)
            values['verified_at']=datetime.now(timezone.utc).isoformat()
            temporary=state/'discord-connection.tmp'
            temporary.write_bytes(encrypt_secret(json.dumps(values).encode(),key))
            temporary.replace(state/'discord-connection.bin')
            (state/'discord-connection-status.json').write_text(json.dumps({
                'credential_verified':True,'application_id':application_id,
                'verified_at':values['verified_at'],'notifications_enabled':False}),encoding='utf-8')
            token='';values.clear()
            messagebox.showinfo('Saved securely','Discord bot identity verified and token saved encrypted.\nNotifications are still off until setup and checks finish.')
            window.destroy()
        except ValueError as exc:
            status.set(str(exc));button.config(state='normal')
        except Exception as exc:
            status.set('Connection failed ('+type(exc).__name__+'). Check the token and internet; nothing was activated.')
            button.config(state='normal')
    button=tk.Button(window,text='Verify and save encrypted',command=save);button.pack(pady=12)
    window.mainloop()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--manifest',type=Path,required=True);p.add_argument('--application-id',required=True)
    a=p.parse_args()
    try:main(a.manifest,a.application_id)
    except Exception:raise SystemExit(1) from None
