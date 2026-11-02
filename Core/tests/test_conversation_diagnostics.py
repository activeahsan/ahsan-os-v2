"""Provider-free diagnostic privacy, coverage and proposed confirmation gates."""
import base64
from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import select

from ahsan_os.models import Conversation, JobRun
from ahsan_os.services.conversation_history import encrypt_history, decrypt_history
from ahsan_os.services.conversation_diagnostics import collect_page, read_cursor, collect_daily
from ahsan_os.services.confirmation_candidate import assess
from tools.diagnostic_review import apply_reviews, summarize


def turn(session, settings, identity, *, owner=None, privacy='sensitive', at=None, text='Synthetic private narrative'):
    row = Conversation(user_id=owner or settings.user_id, source='telegram', source_event_id=identity,
        role='user', privacy_class=privacy, content='', ciphertext=encrypt_history(text.encode(), settings),
        created_at=at or datetime.now(timezone.utc))
    session.add(row)
    session.flush()
    return row


def test_collection_is_not_review_and_plaintext_does_not_escape(session, settings):
    turn(session, settings, 'test', text='PersonalSecretNeverPrint')
    page = collect_page(session, settings)
    assert page['collected'] == 1
    assert page['contextually_reviewed'] == page['outcome_verified'] == 0
    assert 'PersonalSecretNeverPrint' not in json.dumps(page)
    raw = json.loads(decrypt_history(base64.b64decode(page['encrypted_packet']), settings, purpose='diagnostics'))
    assert len(raw['turns']) == 1 and raw['owner'] == settings.user_id


def test_owner_local_and_aggregate_exclusions(session, settings):
    turn(session, settings, 'own')
    turn(session, settings, 'foreign', owner='foreign')
    turn(session, settings, 'local', privacy='local_only')
    turn(session, settings, 'aggregate', privacy='aggregate_only')
    assert collect_page(session, settings)['collected'] == 1


def test_linked_event_cannot_override_owner_or_privacy(session, settings):
    from ahsan_os.models import Event
    event = Event(user_id=settings.user_id, source='test', source_event_id='restricted',
        event_type='test', occurred_at_utc=datetime.now(timezone.utc), source_timezone='UTC',
        operational_timezone='UTC', operational_date=datetime.now(timezone.utc).date(), privacy_class='local_only')
    session.add(event); session.flush()
    row = turn(session, settings, 'linked'); row.event_id = event.event_id; session.flush()
    assert collect_page(session, settings)['collected'] == 0


def test_pagination_same_timestamp_no_skipped_turns(session, settings):
    at = datetime.now(timezone.utc) - timedelta(minutes=5)
    for i in range(5):
        turn(session, settings, str(i), at=at)
    page = collect_page(session, settings, limit=2)
    ids = {t['turn_id'] for t in page['turns']}
    assert page['remaining'] == 3
    second = collect_page(session, settings, cursor=page['next_cursor'], limit=2)
    assert second['remaining'] == 1
    third = collect_page(session, settings, cursor=second['next_cursor'], limit=2)
    ids.update(t['turn_id'] for t in second['turns'] + third['turns'])
    assert len(ids) == 5 and third['remaining'] == 0


def test_cursor_cannot_be_tampered_or_reused_by_other_owner(session, settings):
    turn(session, settings, 'one')
    cursor = collect_page(session, settings)['next_cursor']
    assert read_cursor(settings, cursor)['owner'] == settings.user_id
    settings.user_id = 'another'
    with pytest.raises(ValueError):
        read_cursor(settings, cursor)
    with pytest.raises(ValueError):
        read_cursor(settings, 'malformed')


def test_new_daily_window_can_resume_without_recollecting_old_turns(session, settings):
    at = datetime.now(timezone.utc)-timedelta(hours=1)
    turn(session, settings, 'first', at=at)
    page = collect_page(session, settings, through=at+timedelta(minutes=1))
    turn(session, settings, 'new', at=at+timedelta(minutes=2))
    assert collect_page(session, settings, cursor=page['next_cursor'])['collected'] == 0
    renewed = collect_page(session, settings, cursor=page['next_cursor'], refresh_window=True)
    assert renewed['collected'] == 1 and renewed['remaining'] == 0


def test_byte_overflow_is_backlog_not_review(session, settings):
    turn(session, settings, 'one', text='x' * 10000)
    page = collect_page(session, settings, byte_limit=100)
    assert page['oversize_first_turn'] and page['remaining'] == 1
    assert page['next_cursor'] is None and page['collected'] == 0


def test_collector_disabled_has_no_side_effects(session, settings):
    assert collect_daily(session, settings) is None
    assert not session.scalar(select(JobRun))


def test_daily_collector_due_idempotent_encrypted_and_not_reviewed(session, settings):
    settings.conversation_diagnostics_enabled = True
    now = datetime.now(timezone.utc).replace(hour=5, minute=0)
    turn(session, settings, 'one', at=now-timedelta(hours=1))
    assert collect_daily(session, settings, now-timedelta(hours=2)) is None
    result = collect_daily(session, settings, now)
    assert result['collected'] == 1 and result['reviewed'] == 0
    assert collect_daily(session, settings, now) is None
    row = session.scalar(select(JobRun))
    assert 'Synthetic private narrative' not in json.dumps(row.detail)


def test_review_counts_do_not_advance_on_insufficient_context():
    state = {'turns': {'one': {'screened': True, 'evidence_refs': ['record-a']}}}
    revised = apply_reviews(state, [{'turn_id': 'one', 'verdict': 'insufficient_context'}])
    assert summarize(revised)['contextually_reviewed'] == 0
    assert summarize(state)['contextually_reviewed'] == 0
    with pytest.raises(ValueError):
        apply_reviews(state, [{'turn_id': 'one', 'verdict': 'no_issue', 'outcome': 'verified', 'evidence': ['uncollected']}])
    with pytest.raises(ValueError):
        apply_reviews(state, [{'turn_id': 'foreign', 'verdict': 'no_issue'}])
    revised = apply_reviews(state, [{'turn_id': 'one', 'verdict': 'no_issue', 'outcome': 'verified', 'evidence': ['record-a']}])
    assert summarize(revised)['outcome_verified'] == 1


PAYLOAD = {'operation': 'commitment_batch', 'parameters': {'items': [
    {'operation': 'commitment_create', 'parameters': {'title': 'Synthetic task A'}},
    {'operation': 'commitment_create', 'parameters': {'title': 'Synthetic task B'}}]}}
GUARDS = dict(exact_context=True, owner_matches=True, unexpired=True, permissions_match=True,
              revisions_match=True, fingerprint_matches=True)
TEXT = 'Confirmed all of them but no time schedule is required'


def test_original_confirmation_handler_misses_reported_phrase():
    from ahsan_os.services.telegram_actions import handle_confirmation
    # Existing path exits before database access. This is the reproduced defect,
    # not a claim that the unwired candidate is deployed or generally semantic.
    assert handle_confirmation(None, None, TEXT) is None


def test_candidate_recognizes_same_unscheduled_batch_not_authorization():
    assert assess(TEXT, PAYLOAD, **GUARDS) == 'same_preview_confirmation_candidate'
    scheduled = json.loads(json.dumps(PAYLOAD))
    scheduled['parameters']['items'][0]['parameters']['start'] = '2026-10-16T12:00:00+05:00'
    assert assess(TEXT, scheduled, **GUARDS) == 'revised_preview_required'
    assert assess(TEXT, PAYLOAD, completed=True, **GUARDS) == 'existing_receipt_required'


@pytest.mark.parametrize('guard', list(GUARDS))
def test_candidate_does_not_bypass_binding(guard):
    values = {**GUARDS, guard: False}
    assert assess(TEXT, PAYLOAD, **values) == 'clarify'


@pytest.mark.parametrize('text', ['Do not confirm all of them', 'Confirm only one', 'Okay', 'They said confirm all of them'])
def test_candidate_refuses_ambiguous_negated_partial_text(text):
    assert assess(text, PAYLOAD, **GUARDS) == 'unrecognized'


def test_candidate_rejects_quoted_authority():
    assert assess(TEXT, PAYLOAD, quoted_or_forwarded=True, **GUARDS) == 'clarify'


def test_diagnostic_api_owner_auth_and_default_disabled(session, settings):
    from fastapi import HTTPException
    from ahsan_os.api import conversation_diagnostic_page
    with pytest.raises(HTTPException) as error:
        conversation_diagnostic_page(cursor=None, limit=1, authorization='Bearer wrong', session=session, settings=settings)
    assert error.value.status_code == 401
    with pytest.raises(HTTPException) as error:
        conversation_diagnostic_page(cursor=None, limit=1, authorization='Bearer '+settings.core_service_secret,
                                     session=session, settings=settings)
    assert error.value.status_code == 404
    assert not session.scalar(select(JobRun))


def test_diagnostic_api_read_only_and_cursor_failure_sanitized(session, settings):
    from fastapi import HTTPException
    from ahsan_os.api import conversation_diagnostic_page
    settings.conversation_diagnostics_enabled = True
    turn(session, settings, 'one')
    page = conversation_diagnostic_page(cursor=None, limit=1, authorization='Bearer '+settings.core_service_secret,
                                      session=session, settings=settings)
    assert page['collected'] == 1 and not session.scalar(select(JobRun))
    with pytest.raises(HTTPException) as error:
        conversation_diagnostic_page(cursor='private-invalid-input', limit=1,
            authorization='Bearer '+settings.core_service_secret, session=session, settings=settings)
    assert error.value.status_code == 422 and 'private-invalid-input' not in str(error.value.detail)


def test_opt_in_trace_stores_only_allowlisted_application_metadata(session, settings):
    from ahsan_os.services.conversation_diagnostics import record_trace
    body = {'actions': [], 'delivery_job_ids': [], 'private_text': 'Never copy this', 'event_id': 'foreign'}
    record_trace(session, settings, 'source', body)
    assert not session.scalar(select(JobRun))
    settings.conversation_diagnostics_enabled = True
    record_trace(session, settings, 'source', body)
    session.flush()
    row = session.scalar(select(JobRun))
    assert 'Never copy this' not in json.dumps(row.detail) and not row.detail['canonical_event_exists']
    record_trace(session, settings, 'source', body)
    session.flush()
    assert len(list(session.scalars(select(JobRun)))) == 1


def test_offline_run_does_not_overwrite_live_issue_evidence(tmp_path, monkeypatch):
    from tools import diagnostic_review
    monkeypatch.setattr(diagnostic_review, 'OUTPUT', tmp_path)
    path = tmp_path/'issues.json'
    original = {'issues': [{'id': 'GOOGLE-001', 'last_observation': {'authorization_required_count': 3}}]}
    path.write_text(json.dumps(original))
    diagnostic_review.reconcile_issues({'started_at': 'synthetic', 'coverage': {'collected': 0}})
    assert json.loads(path.read_text()) == original


def test_scheduler_summary_distinguishes_future_closed_and_overdue():
    from tools.diagnostic_review import scheduler_summary
    now = datetime(2026, 10, 16, 5, tzinfo=timezone.utc)
    result = scheduler_summary([
        {'status': 'scheduled', 'expires_at': (now-timedelta(hours=1)).isoformat()},
        {'status': 'scheduled', 'expires_at': (now+timedelta(hours=1)).isoformat()},
        {'status': 'completed'}, {'status': 'expired'}, {'status': 'deferred', 'expires_at': 'invalid'}], now)
    assert result['unresolved_past_useful_window'] == 1
    assert result['invalid_expiry_records'] == 1


def test_fresh_packet_import_is_get_only_and_drops_extra_source_fields(monkeypatch):
    from tools import diagnostic_review, verify_staging
    monkeypatch.setattr(verify_staging, '_load_secrets', lambda: {'CORE_SERVICE_SECRET': 'synthetic-only'})
    seen = []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs['follow_redirects'] is False
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, path, params):
            seen.append((path, params))
            from types import SimpleNamespace
            body = {'version': 1, 'through': '2026-10-16T00:00:00+00:00', 'collected': 1,
                'remaining': 0, 'oversize_first_turn': False, 'next_cursor': 'signed',
                'encrypted_packet': base64.b64encode(b'synthetic-encrypted-placeholder').decode(),
                'turns': [{'turn_id': 'a'*24, 'at': '2026-10-16T00:00:00+00:00', 'message_count': 2,
                    'assistant_present': True, 'actions': [], 'deliveries': [], 'private_text': 'Do not copy'}]}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)
    monkeypatch.setattr(diagnostic_review.httpx, 'Client', Client)
    page = diagnostic_review.fresh_page('previous-signed')
    assert len(seen) == 1 and seen[0][0] == '/v1/system/conversation-diagnostics'
    assert seen[0][1]['cursor'] == 'previous-signed'
    assert 'Do not copy' not in json.dumps(page)


def test_fresh_receipts_replace_stale_metadata_and_invalidate_old_review():
    from tools.diagnostic_review import merge_turn
    row={'turn_id':'a'*24,'at':'2026-10-16','message_count':2,'assistant_present':True,
         'actions':[{'id':'b'*24,'status':'proposed'}],'deliveries':[]}
    prior=merge_turn(row,{},'packet-one')
    prior.update(contextually_reviewed=True,outcome_verified=True,verdict='no_issue')
    same=merge_turn(row,prior,'packet-two')
    assert same['contextually_reviewed'] and same['outcome_verified']
    changed={**row,'actions':[{'id':'b'*24,'status':'completed'}]}
    current=merge_turn(changed,prior,'packet-three')
    assert current['actions'][0]['status']=='completed'
    assert not current['contextually_reviewed'] and not current['outcome_verified']
