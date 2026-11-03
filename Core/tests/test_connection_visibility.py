from ahsan_os.models import ConnectionStatus, utc_now
from ahsan_os.services.connections import active_connection_snapshots


def row(name, **kwargs):
    values = dict(status='healthy', details={}, manual_intervention_required=False)
    values.update(kwargs)
    return ConnectionStatus(integration=name, **values)


def test_retired_entries_hidden_without_mutating_history(settings):
    settings.notification_channel = 'discord'
    rows = [row(n, last_success_at=utc_now()) for n in
            ['windows_worker', 'obsidian', 'telegram', 'discord', 'cloud_worker']]
    before = [(r.integration, r.status, r.last_success_at, dict(r.details)) for r in rows]
    assert [r['integration'] for r in active_connection_snapshots(rows, settings)] == ['discord', 'cloud_worker']
    assert before == [(r.integration, r.status, r.last_success_at, r.details) for r in rows]


def test_pulshealth_hidden_only_after_verified_replacement(settings):
    rows = [row('pulshealth'), row('healthysync'), row('apple_health', details={'transport': 'healthysync'})]
    assert 'pulshealth' in [r['integration'] for r in active_connection_snapshots(rows, settings)]
    rows[1].last_success_at = utc_now()
    assert 'pulshealth' not in [r['integration'] for r in active_connection_snapshots(rows, settings)]
    rows[2].details = {}
    assert 'pulshealth' in [r['integration'] for r in active_connection_snapshots(rows, settings)]


def test_active_errors_and_authorization_requirements_not_hidden(settings):
    rows = [row(n, status='requires_authorization', manual_intervention_required=True)
            for n in ['google_drive', 'google_calendar', 'google_sheets']]
    rows.append(row('cloud_vault', status='error', failure_category='sync_failed'))
    snapshots = active_connection_snapshots(rows, settings)
    assert len(snapshots) == 4
    assert all(r['manual_intervention_required'] for r in snapshots[:3])
    assert snapshots[-1]['failure_category'] == 'sync_failed'


def test_telegram_remains_visible_when_selected(settings):
    settings.notification_channel = 'telegram'
    assert active_connection_snapshots([row('telegram')], settings)[0]['integration'] == 'telegram'
