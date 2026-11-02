# Ahsan OS maintenance

Read README.md and docs/OPERATIONS.md before running services. Core is authoritative;
Dashboard proxies authenticated requests to Core. Retain the exact preview,
owner approval, fingerprint, revision and receipt checks for canonical writes.

Never commit credentials, encryption keys, database contents, personal records,
logs, diagnostic packets or backups. Use deployment configuration outside this
checkout. Do not run retired Core/app.py or Core/ahsan_os/windows_worker.py.

The newer Railway snapshot has been recovered and restored exactly (42 tables,
19727 rows, migration 0014). Core and PostgreSQL run on the desktop; the existing
owner-private Sites dashboard/connector now point to its authenticated HTTPS
Funnel. Do not create a replacement website or change its audience.

The owner has changed the notification channel from Telegram to Discord.
The local worker remains DISABLED pending a verified Discord integration. Do not
activate Telegram delivery, replay old queues, or change the two blocked inbound
items. Implement Discord owner authentication, equivalent completion/approval
controls and provider-denied tests before enabling prospective notifications.
Do not claim Discord is connected until its bot and owner have been verified.

Core requires Python 3.13+ and PostgreSQL for production. Install Core/requirements.txt
inside Core/.venv. Dashboard requires Node 22.13+ and the pinned pnpm version from
Dashboard/package.json. Use its lockfile; do not rewrite working modules.

Run focused tests against isolated databases and provider-denied fixtures.
Never use personal production rows as test fixtures or send test reminders without
specific approval. Report local tests, public reachability and phone acceptance
as separate facts.
