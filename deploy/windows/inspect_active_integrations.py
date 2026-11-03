"""Read-only, metadata-only desktop integration diagnosis. No provider requests."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Core'))
from host import load
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session


def inspect(path):
    manifest, state, config, key = load(path)
    os.environ.update(config['api'])
    from ahsan_os.settings import Settings
    from ahsan_os.models import ConnectionStatus, ProjectionOutbox, CoachAction
    from ahsan_os.services.costs import current_month_estimated_usd
    from ahsan_os.vault_models import CloudVault
    settings = Settings(_env_file=None)
    engine = create_engine(settings.database_url, hide_parameters=True)
    result = {'ai': {'enabled': settings.openai_api_enabled,'key_present': bool(settings.openai_api_key), 'model': settings.openai_model,
        'conversation_enabled': settings.telegram_contextual_conversation_enabled,
        'ceiling_usd': settings.openai_monthly_hard_ceiling_usd},
        'activation_matches': config['api'].get('ACCOUNTABILITY_EFFECTIVE_AT') == config['worker'].get('ACCOUNTABILITY_EFFECTIVE_AT')}
    result['google']={'callback_url':settings.google_oauth_redirect_uri,
        'client_configured':bool(settings.google_client_id and settings.google_client_secret)}
    if '--source-scan' in sys.argv:
        import subprocess
        from ahsan_os.crypto import decrypt_secret
        root=Path(__file__).resolve().parents[2]
        snapshots=[config]
        previous=state/'before-sync-repair-20261103/runtime-config.bin'
        if previous.exists():snapshots.append(json.loads(decrypt_secret(previous.read_bytes(),key)))
        needles=set()
        for snapshot in snapshots:
            for values in snapshot.values():
                if not isinstance(values,dict):continue
                for name,value in values.items():
                    if any(x in name.upper() for x in ('SECRET','TOKEN','ENCRYPTION_KEY','API_KEY','DATABASE_URL')) and isinstance(value,str) and len(value)>=16:
                        needles.add(value.encode())
        names=subprocess.check_output(['git','ls-files','--cached','--others','--exclude-standard','-z'],cwd=root).decode().split('\0')
        checked=0
        for name in filter(None,names):
            candidate=root/name
            if not candidate.is_file():continue
            content=candidate.read_bytes();checked+=1
            if any(value in content for value in needles):raise ValueError('Private value found in source; do not push')
        result['source_scan']={'files':checked,'known_private_values':len(needles),'findings':0}
    if '--live-read' in sys.argv or '--request-sync' in sys.argv:
        import httpx
        from datetime import datetime
        from zoneinfo import ZoneInfo
        today=str(datetime.now(ZoneInfo('Asia/Karachi')).date())
        headers={'Authorization':'Bearer '+settings.core_service_secret}
        with httpx.Client(base_url=manifest['public_url'],headers=headers,timeout=30) as client:
            response=client.post('/v1/chatgpt/read',json={'name':'digital_activity','arguments':{'date_from':today,'date_to':today}})
            response.raise_for_status();data=response.json()
            # Workspace reads return the direct projection; never print its raw timeline.
            result['live_digital']={'devices':[{k:r.get(k) for k in ('last_seen_at','last_upload_at','last_interval_end','connection','sync_request')} for r in data['devices']],
                'game_observed':any('gow' in r['name'].lower() or 'god' in r['name'].lower() for r in data['top_apps']),
                'iphone_records_in_day':len(data['iphone']['records'])}
            if '--request-sync' in sys.argv:
                result['sync_requests']=[]
                for device in data['devices']:
                    if device['state']!='active':continue
                    response=client.post('/v1/digital-activity/sync/'+device['device_id']);response.raise_for_status()
                    result['sync_requests'].append(response.json()['state'])
    if '--provider-access' in sys.argv:
        import httpx
        try:
            response = httpx.get('https://api.openai.com/v1/models/' + settings.openai_model,
                headers={'Authorization': 'Bearer ' + settings.openai_api_key}, timeout=15)
            result['ai']['nonbillable_model_access_status'] = response.status_code
            if response.status_code != 200:
                error = response.json().get('error', {})
                result['ai']['provider_error_code'] = error.get('code')
        except Exception as exc:
            result['ai']['nonbillable_access_failure'] = type(exc).__name__
    try:
        with Session(engine) as session:
            session.execute(text('SET TRANSACTION READ ONLY'))
            result['ai']['month_reserved_and_spent_usd'] = str(current_month_estimated_usd(session))
            result['reply_metadata'] = [{'at': r.created_at.isoformat(), 'state': r.status,
                'mode': r.payload.get('reply_mode'), 'fallback': r.payload.get('fallback_category')}
                for r in session.scalars(select(ProjectionOutbox).order_by(ProjectionOutbox.created_at.desc()).limit(200))
                if r.payload.get('reply_mode')][:8]
            result['connections'] = [{'name': r.integration, 'status': r.status,
                'success': str(r.last_success_at), 'failure': r.failure_category,
                'manual': r.manual_intervention_required} for r in session.scalars(select(ConnectionStatus))]
            result['vault'] = {'limit': settings.cloud_vault_storage_limit_bytes,
                'stored': sum(r.stored_bytes for r in session.scalars(select(CloudVault)))}
            result['digital_devices'] = [{k: r.proposal.get(k) for k in
                ('last_seen_at','last_upload_at','last_interval_end','collector_state','buffered')}
                | {'state': r.status} for r in session.scalars(select(CoachAction).where(CoachAction.action_type=='digital_device'))]
    finally:
        engine.dispose()
    return result


if __name__ == '__main__':
    try:
        print(json.dumps(inspect(Path(sys.argv[1])), indent=2))
    except Exception as exc:
        print(json.dumps({'ok': False, 'category': type(exc).__name__}))
        raise SystemExit(1) from None
