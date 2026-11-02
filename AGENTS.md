# Ahsan OS maintenance

Read README.md and docs/OPERATIONS.md before running services. Core is authoritative;
Dashboard proxies authenticated requests to Core. Retain the exact preview,
owner approval, fingerprint, revision and receipt checks for canonical writes.

Never commit credentials, encryption keys, database contents, personal records,
logs, diagnostic packets or backups. Use deployment configuration outside this
checkout. Do not run retired Core/app.py or Core/ahsan_os/windows_worker.py.

Production activation is PAUSED by the owner pending recovery of a newer database
than the October 23, 2026 00:00 UTC cloud snapshot. No production worker, webhook
switch, public tunnel, restored-record mutation or notification replay is approved
until that data decision is resolved. Read-only recovery and isolated restoration
are permitted. Keep the two blocked Telegram inbound items blocked.

Core requires Python 3.13+ and PostgreSQL for production. Install Core/requirements.txt
inside Core/.venv. Dashboard requires Node 22.13+ and the pinned pnpm version from
Dashboard/package.json. Use its lockfile; do not rewrite working modules.

Run focused tests against isolated databases and provider-denied fixtures.
Never use personal production rows as test fixtures or send test reminders without
specific approval. Report local tests, public reachability and phone acceptance
as separate facts.
