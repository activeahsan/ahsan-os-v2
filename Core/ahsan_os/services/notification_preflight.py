"""Recheck unsolicited messages against current canonical answers at delivery."""
import base64
from datetime import date,timedelta
from .conversation_history import encrypt_history,owned_conversations
from ..operational_time import ensure_aware


def refresh(session,settings,job,now):
    if not job.payload.get('routine_notification'):return None
    if job.payload.get('prayer'):
        from .prayers import history,preferences
        p=preferences(session,settings)
        if job.payload['prayer'] not in p.reminders:return 'prayer_reminder_disabled'
        if job.payload.get('prayer_preferences_version',p.version)!=p.version:return 'prayer_preferences_changed'
        row=next((r for r in history(session,settings,7) if r['date']==job.payload.get('prayer_date')),None)
        if row and row['prayers'][job.payload['prayer']]['state']!='unknown':return 'prayer_already_answered'
    if job.payload.get('checkin_kind') or job.payload.get('anomaly_event_id'):
        recent=owned_conversations(session,settings.user_id,20)
        if any(r.role=='user' and ensure_aware(r.created_at)>now-timedelta(minutes=10) for r in recent):
            return 'active_conversation'
    if job.payload.get('pulse_fields'):
        from .pulse_state import effective_pulse
        pulse=effective_pulse(session,settings.user_id,date.fromisoformat(job.payload['pulse_date']))
        fields=[f for f in job.payload['pulse_fields'] if pulse is None or getattr(pulse,f) is None]
        if fields!=job.payload['pulse_fields']:
            from .telegram_delivery import reply_text
            text=reply_text(job,settings)
            # Replace the complete rating question, never append a new one to stale text.
            import re
            text=re.sub(r'If useful, reply with [^.]+\.',
                ('If useful, reply with '+', '.join(fields)+' from 0–10.') if fields else '',text)
            job.payload={**job.payload,'pulse_fields':fields,
                'reply_ciphertext':base64.b64encode(encrypt_history(text.encode(),settings)).decode()}
        if not fields and job.payload.get('rest_day_optional'):return 'ratings_already_answered'
    return None
