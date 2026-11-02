import json
from datetime import datetime, timezone

import pytest

from ahsan_os.crypto import generate_keypair, unseal
from ahsan_os.models import Conversation, EncryptedEnvelope, Event, ProjectionOutbox
from ahsan_os.schemas import Interpretation, PrivacyClass
from ahsan_os.services.ai import AIInterpretationResult
from ahsan_os.services.telegram import process_telegram_update


@pytest.mark.asyncio
async def test_cloud_public_key_can_be_supplied_by_environment(session, settings, monkeypatch):
    private, public = generate_keypair()
    settings.worker_public_key = public
    settings.worker_public_key_path = settings.worker_public_key_path.parent / "missing-public.key"
    update = {
        "update_id": 699,
        "message": {
            "message_id": 69,
            "date": int(datetime(2026, 9, 29, 12, tzinfo=timezone.utc).timestamp()),
            "from": {"id": 12345},
            "chat": {"id": 12345},
            "text": "A private note supplied through the cloud public key path.",
        },
    }

    def fake_interpret(self, db, text, **kwargs):
        return AIInterpretationResult(
            Interpretation(
                event_type="reflection.logged",
                privacy_class=PrivacyClass.LOCAL_ONLY,
                confidence=1,
                safe_summary="Private note captured.",
                assistant_reply="Captured locally.",
            )
        )

    async def fake_send(*args, **kwargs):
        return None

    monkeypatch.setattr("ahsan_os.services.telegram.AIInterpreter.interpret", fake_interpret)
    monkeypatch.setattr("ahsan_os.services.telegram.send_message", fake_send)
    await process_telegram_update(session, settings, json.dumps(update).encode())
    envelope = session.query(EncryptedEnvelope).one()
    assert unseal(envelope.ciphertext, private)


@pytest.mark.asyncio
async def test_sensitive_plaintext_never_enters_cloud_columns(session, settings, monkeypatch):
    private, public = generate_keypair()
    settings.worker_private_key_path.parent.mkdir(parents=True)
    settings.worker_private_key_path.write_text(private, encoding="ascii")
    settings.worker_public_key_path.write_text(public, encoding="ascii")
    secret_text = "This is a private intimate detail that must stay local."
    update = {
        "update_id": 700,
        "message": {
            "message_id": 70,
            "date": int(datetime(2026, 9, 29, 12, tzinfo=timezone.utc).timestamp()),
            "from": {"id": 12345},
            "chat": {"id": 12345},
            "text": secret_text,
        },
    }

    def fake_interpret(self, db, text, **kwargs):
        return AIInterpretationResult(
            Interpretation(
                event_type="reflection.logged",
                privacy_class=PrivacyClass.LOCAL_ONLY,
                confidence=1,
                safe_summary=f"Unsafe model echo: {secret_text}",
                assistant_reply="Got it. Kept local.",
            )
        )

    async def fake_send(*args, **kwargs):
        return None

    monkeypatch.setattr("ahsan_os.services.telegram.AIInterpreter.interpret", fake_interpret)
    monkeypatch.setattr("ahsan_os.services.telegram.send_message", fake_send)

    result = await process_telegram_update(session, settings, json.dumps(update).encode())
    assert result["privacy_class"] == "local_only"
    conversations = session.query(Conversation).all()
    assert not conversations  # No cloud-readable conversation copy of restricted text.
    assert session.query(Event).count() == 0
    envelope = session.query(EncryptedEnvelope).one()
    assert secret_text.encode() not in envelope.ciphertext
    assert secret_text.encode() in unseal(envelope.ciphertext, private)


@pytest.mark.asyncio
async def test_duplicate_non_sensitive_update_creates_one_event_and_reply(session, settings, monkeypatch):
    private, public = generate_keypair()
    settings.worker_private_key_path.parent.mkdir(parents=True)
    settings.worker_private_key_path.write_text(private, encoding="ascii")
    settings.worker_public_key_path.write_text(public, encoding="ascii")
    update = {
        "update_id": 701,
        "message": {
            "message_id": 71,
            "date": int(datetime(2026, 9, 29, 12, tzinfo=timezone.utc).timestamp()),
            "from": {"id": 12345},
            "chat": {"id": 12345},
            "text": "I completed 10 verified calls.",
        },
    }

    def fake_interpret(self, db, text, **kwargs):
        return AIInterpretationResult(
            Interpretation(
                event_type="completion.verified",
                privacy_class=PrivacyClass.NON_SENSITIVE,
                confidence=1,
                safe_summary="Completed ten verified calls.",
                assistant_reply="Logged the ten calls.",
            )
        )

    monkeypatch.setattr("ahsan_os.services.telegram.AIInterpreter.interpret", fake_interpret)
    body = json.dumps(update).encode()
    first = await process_telegram_update(session, settings, body)
    second = await process_telegram_update(session, settings, body)
    assert first["event_id"] == second["event_id"]
    assert session.query(Event).count() == 1
    assert session.query(Conversation).filter(Conversation.role!='source').count() == 2
    assert session.query(Conversation).filter(Conversation.role=='source').count() == 1
    assert all(not row.content and row.ciphertext for row in session.query(Conversation))
    assert session.query(ProjectionOutbox).filter_by(target="telegram").count() == 1
    assert session.query(EncryptedEnvelope).count() == 1
    reply = session.query(ProjectionOutbox).filter_by(target='telegram').one()
    assert 'text' not in reply.payload and reply.payload.get('reply_ciphertext')


@pytest.mark.asyncio
async def test_sensitive_reply_is_durable_without_regenerating_on_webhook_retry(session, settings, monkeypatch):
    private, public = generate_keypair()
    settings.worker_private_key_path.parent.mkdir(parents=True)
    settings.worker_private_key_path.write_text(private, encoding="ascii")
    settings.worker_public_key_path.write_text(public, encoding="ascii")
    update = {
        "update_id": 702,
        "message": {
            "message_id": 72,
            "date": int(datetime(2026, 9, 29, 12, tzinfo=timezone.utc).timestamp()),
            "from": {"id": 12345},
            "chat": {"id": 12345},
            "text": "A private note that must stay local.",
        },
    }

    def fake_interpret(self, db, text, **kwargs):
        return AIInterpretationResult(
            Interpretation(
                event_type="reflection.logged",
                privacy_class=PrivacyClass.LOCAL_ONLY,
                confidence=1,
                safe_summary="Private note captured.",
                assistant_reply="Captured locally.",
            )
        )

    attempts = 0

    async def flaky_send(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary Telegram failure")

    monkeypatch.setattr("ahsan_os.services.telegram.AIInterpreter.interpret", fake_interpret)
    monkeypatch.setattr("ahsan_os.services.telegram.send_message", flaky_send)
    body = json.dumps(update).encode()
    await process_telegram_update(session, settings, body)
    assert session.query(Event).count() == 0
    assert session.query(EncryptedEnvelope).one().status == "quarantined_local_only"

    retry = await process_telegram_update(session, settings, body)
    assert retry['duplicate'] is True
    assert session.query(Event).count() == 0
    assert session.query(ProjectionOutbox).filter_by(target='telegram').count() == 1
    from ahsan_os.services.telegram_delivery import reply_text
    assert 'not sent to AI' in reply_text(session.query(ProjectionOutbox).filter_by(target='telegram').one(),settings)
    assert attempts == 0  # The worker delivers the committed encrypted reply.
