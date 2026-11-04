"""One owner-coordinated notification only; never creates canonical personal data."""
import argparse, asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'Core'))
from host import load


async def send(path):
    from ahsan_os.settings import Settings
    from ahsan_os.services import discord_channel
    manifest, state, config, _ = load(path)
    old = os.environ.copy()
    try:
        os.environ.update(config['api']); settings = Settings(_env_file=None)
    finally:
        os.environ.clear(); os.environ.update(old)
    if settings.notification_channel != 'discord': raise ValueError('Discord is not the active channel')
    await discord_channel.verify_destination(settings)
    receipt_path = state/'phone-acceptance-20261104.json'
    # Claim before the provider call. An uncertain result never permits a resend.
    with receipt_path.open('x', encoding='utf-8') as file:
        json.dump({'state': 'attempted', 'phone_acceptance': 'pending'}, file)
    try:
        ids = await discord_channel.send_message(settings, settings.telegram_allowed_user_id,
            'Ahsan OS — notification test. This checks your phone alert only; no check-in, journal or other personal record has been changed.',
            {'inline_keyboard': [[{'text':'Open ChatGPT', 'url':'https://chatgpt.com/'}]]}, routine=True)
        message = await discord_channel.api(settings, 'GET', '/channels/'+settings.discord_dm_channel_id+'/messages/'+str(ids[0]))
        result = {'state': 'provider_accepted', 'message_ids': ids,
                  'independent_message_readback': message.get('id') == str(ids[0]),
                  'owner_mention_verified': any(u.get('id') == settings.discord_owner_id for u in message.get('mentions', [])),
                  'notification_suppressed': bool(message.get('flags',0)&4096),
                  'phone_acceptance': 'pending'}
    except Exception as exc:
        result = {'state':'uncertain_do_not_resend', 'category':type(exc).__name__, 'phone_acceptance':'pending'}
    receipt_path.write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--manifest',required=True,type=Path)
    try: print(json.dumps(asyncio.run(send(parser.parse_args().manifest))))
    except Exception as exc:
        print(json.dumps({'sent':False,'category':type(exc).__name__})); sys.exit(1)
