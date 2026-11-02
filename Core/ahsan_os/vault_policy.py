"""Conservative credential exclusion; not a promise of universal secret detection."""
import re

PATTERNS=[
    re.compile(r'\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}'),
    re.compile(r'\bGOCSPX-[A-Za-z0-9_-]{20,}'),
    re.compile(r'\b(?:ghp_|github_pat_)[A-Za-z0-9_]{24,}'),
    re.compile(r'\b\d{5,20}:[A-Za-z0-9_-]{25,}'),
    re.compile(r'(?i)\bBearer\s+[A-Za-z0-9_-]{24,}'),
    re.compile(r'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----'),
]


def credential_path(path):
    parts=path.casefold().split('/')
    return any(p in ('credentials','secrets','passwords') for p in parts) or parts[-1] in (
        'credentials.md','secrets.md','passwords.md','api keys.md','private keys.md')


def credential_content(text,settings=None):
    if any(p.search(text) for p in PATTERNS):return True
    if settings:
        for name in ('core_service_secret','sync_service_secret','health_ingest_secret','sheets_webhook_secret',
            'telegram_staging_bot_token','openai_api_key','google_client_secret','google_token_encryption_key',
            'private_index_encryption_key','cloud_vault_encryption_key','cloud_vault_private_key','cloud_backup_encryption_key'):
            value=getattr(settings,name,'')
            if value and len(value)>=24 and value in text:return True
    return False
