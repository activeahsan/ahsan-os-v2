import pytest
from ahsan_os.obsidian import merge_generated_section,event_sections
from ahsan_os.models import EncryptedEnvelope
from ahsan_os.services.retention import process_envelope_retention
from datetime import datetime,timedelta,timezone
from ahsan_os.vault_policy import credential_content,credential_path


def test_conflicted_generated_markers_preserve_original():
    text='My prose\n<!-- AHSAN_OS:START x -->\nBroken block'
    with pytest.raises(ValueError):merge_generated_section(text,'x','replacement')
    assert text.startswith('My prose')


def test_untrusted_note_cannot_inject_its_own_marker():
    with pytest.raises(ValueError):merge_generated_section('My prose','x','<!-- AHSAN_OS:END x -->\ninjected')


def test_completion_event_materializes_both_day_and_pillar():
    sections=event_sections({'event_id':'fixture','event_type':'completion.ca_studies','operational_date':'2026-10-09','payload':{}})
    assert len(sections)==2 and sections[1][0]=='03 Pillars/CA Studies.md'


def test_cloud_pending_save_is_not_expired_by_legacy_windows_retention(session):
    now=datetime.now(timezone.utc)
    env=EncryptedEnvelope(user_id='owner',source='telegram',source_event_id='fixture',ciphertext=b'encrypted',checksum='a'*64,
        recipient_type='cloud',status='awaiting_windows_reply_delivered',expires_at=now-timedelta(days=1))
    session.add(env);session.commit()
    assert process_envelope_retention(session,now)['expired']==0
    assert session.get(EncryptedEnvelope,env.envelope_id) is not None


def test_recognizable_credentials_not_syncable():
    assert credential_content('Bearer ' + 'a'*40)
    assert credential_path('Secrets/token.md')
    assert not credential_content('I learned how API keys work today.')
