"""Provider-denied presentation contracts; no personal records or provider writes."""
import pytest
from ahsan_os.services.dashboard import communication_links, today_data


@pytest.mark.parametrize('channel', ['discord', 'telegram', 'disabled'])
def test_links_follow_configured_channel(session, settings, channel):
    settings.notification_channel = channel
    settings.discord_guild_id = '123456789012345678'
    settings.discord_dm_channel_id = '234567890123456789'
    settings.telegram_bot_username = 'synthetic_bot'
    result = communication_links(session, settings)
    assert result['assistant_url'] == 'https://chatgpt.com/'
    assert result['notification_channel'] == channel
    assert result['notification_url'] == {
        'discord': 'https://discord.com/channels/123456789012345678/234567890123456789',
        'telegram': 'https://t.me/synthetic_bot', 'disabled': None}[channel]


def test_missing_destination_does_not_fall_back_to_retired_telegram(session, settings):
    settings.notification_channel = 'discord'
    settings.discord_guild_id = ''
    assert communication_links(session, settings)['notification_url'] is None


def test_assistant_link_uses_approved_policy(session, settings, monkeypatch):
    from ahsan_os.services import accountability
    monkeypatch.setattr(accountability, 'policy', lambda db, s: (accountability.Policy(assistant_url='https://chatgpt.com/c/synthetic-123'), 1))
    assert communication_links(session, settings)['assistant_url'] == 'https://chatgpt.com/c/synthetic-123'


def test_missing_ratings_do_not_claim_missing_checkin(session, settings):
    result = today_data(session, settings)
    assert 'No mood, energy or stress ratings recorded today.' in result['daily_context']
    assert 'check-in has not been answered' not in result['daily_context']
    assert 'Telegram' not in result['daily_context']
