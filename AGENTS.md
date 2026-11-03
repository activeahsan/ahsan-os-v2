# Ahsan OS maintenance

Read README.md and docs/OPERATIONS.md before running services. Core is authoritative;
Dashboard proxies authenticated requests to Core. Retain the exact preview,
owner approval, fingerprint, revision and receipt checks for canonical writes.

The owner organized project storage under F:\Ahsan OS. Active source is Repository;
the manifest is Private/DesktopHost/production/host.json. PostgreSQL binaries are
Tools/PostgreSQL17/bin. Legacy C: paths are junctions retained for compatibility.
Chats and Private must stay outside Git; do not relocate app-owned global history.

Never commit credentials, encryption keys, database contents, personal records,
logs, diagnostic packets or backups. Use deployment configuration outside this
checkout. Do not run retired Core/app.py or Core/ahsan_os/windows_worker.py.

The newer Railway snapshot has been recovered and restored exactly (42 tables,
19727 rows, migration 0014). Core and PostgreSQL run on the desktop; the existing
owner-private Sites dashboard/connector now point to its authenticated HTTPS
Funnel. Do not create a replacement website or change its audience.

The owner has changed the notification channel from Telegram to Discord.
The local worker is enabled prospectively from November 3, 17:08:50 Asia/Karachi.
Discord bot/owner/private-channel permissions, actual /help reply, fresh worker
heartbeat and authenticated external connector readback passed. Do not activate
Telegram, replay old queues or change the two retained blocked inbound items.
Keep the pinned owner/private destination checks and exact canonical approvals.
Phone push, natural scheduled delivery and voice acceptance are separate from
the verified server exchange; do not claim those have been observed yet.

Core requires Python 3.13+ and PostgreSQL for production. Install Core/requirements.txt
inside Core/.venv. Dashboard requires Node 22.13+ and the pinned pnpm version from
Dashboard/package.json. Use its lockfile; do not rewrite working modules.

Run focused tests against isolated databases and provider-denied fixtures.
Never use personal production rows as test fixtures or send test reminders without
specific approval. Report local tests, public reachability and phone acceptance
as separate facts.

Coaching build: coaching-loop-v1-20261104. Read Core/ahsan_os/services/coaching_loop.py
for quest/evidence invariants. No automatic quest acceptance,
extra quest XP, causal percentages or diagnoses. Preserve report snapshots and
ordinary-device write protection; journal edits need exact review/confirmation.
The clean Obsidian workspace is F:\Ahsan OS\Notes, never the Private root.
Desktop pairing/download verified November 4: 293 active notes match Core exactly,
device acknowledged cursor 1220. Phone sync and real owner edits remain separate.
