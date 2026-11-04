"""Read-only, content-free diagnosis of the pinned notification destination."""
import argparse, asyncio, json, os, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'Core'))
from host import load


async def inspect(path):
    import httpx
    from ahsan_os.settings import Settings
    from ahsan_os.services import discord_channel
    manifest, state, config, _ = load(path)
    old = os.environ.copy()
    try:
        os.environ.update(config['api'])
        settings = Settings(_env_file=None)
    finally:
        os.environ.clear(); os.environ.update(old)
    result = {'channel': settings.notification_channel,
              'api_worker_channel_agree': config['api'].get('NOTIFICATION_CHANNEL') == config['worker'].get('NOTIFICATION_CHANNEL'),
              'paid_ai_disabled': all(str(config[r].get('OPENAI_API_ENABLED')).lower() == 'false' for r in ('api', 'worker'))}
    await discord_channel.verify_destination(settings)
    result['private_destination_verified'] = True
    channel = await discord_channel.api(settings, 'GET', '/channels/'+settings.discord_dm_channel_id)
    result['channel_is_age_restricted'] = bool(channel.get('nsfw'))
    messages = await discord_channel.api(settings, 'GET', '/channels/'+settings.discord_dm_channel_id+'/messages?limit=30')
    bot_messages = [m for m in messages if (m.get('author') or {}).get('id') == settings.discord_application_id]
    result['recent_bot_messages'] = [{'timestamp': m.get('timestamp'), 'owner_mentioned': any(u.get('id') == settings.discord_owner_id for u in m.get('mentions', [])),
                                    'suppresses_notifications': bool(m.get('flags', 0) & 4096), 'has_controls': bool(m.get('components'))} for m in bot_messages]
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        for name, url in [('telegram', 'https://api.telegram.org'), ('discord', 'https://discord.com/api/v10/gateway'), ('core_https', manifest['public_url']+'/healthz')]:
            started = time.monotonic()
            try:
                response = await client.get(url)
                result[name+'_connectivity'] = {'status': response.status_code, 'elapsed_ms': round((time.monotonic()-started)*1000)}
            except httpx.HTTPError as exc:
                result[name+'_connectivity'] = {'error': type(exc).__name__, 'elapsed_ms': round((time.monotonic()-started)*1000)}
        headers = {'Authorization': 'Bearer '+config['api']['CORE_SERVICE_SECRET']}
        today = await client.get('http://127.0.0.1:'+str(manifest['api_port'])+'/v1/dashboard/today', headers=headers)
        today.raise_for_status(); data = today.json()
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from ahsan_os.services.dashboard import commitment_records
        engine = create_engine(config['api']['DATABASE_URL'], hide_parameters=True)
        try:
            with Session(engine) as session:
                session.connection().exec_driver_sql('SET TRANSACTION READ ONLY')
                active = commitment_records(session, settings, active_only=True)
                result['commitments'] = {'active_in_core': len(active), 'displayed_today': len(data['commitments']),
                                         'outside_active_pillars': sum(c['pillar'] not in data['routine']['active_pillars']+['personal'] for c in active)}
        finally: engine.dispose()
    (state/'notification-diagnosis-20261104.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--manifest', type=Path, required=True)
    try: print(json.dumps(asyncio.run(inspect(parser.parse_args().manifest)), indent=2))
    except Exception as exc:
        print(json.dumps({'ok': False, 'category': type(exc).__name__})); sys.exit(1)
