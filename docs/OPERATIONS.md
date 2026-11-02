# Desktop hosting and recovery

Status: preparation only; activation paused by owner on November 2, 2026.

## Components and access

Dashboard -> authenticated server proxy -> Core -> PostgreSQL.
Worker -> canonical database -> Telegram, Google and encrypted vault projections.
ChatGPT -> existing owner-private connector -> authenticated Core.

The existing dashboard trusts identity headers supplied by its Sites hosting
gateway. A plain local web server must not expose this header-trusting path
publicly. A desktop deployment needs a trusted authentication gateway before
remote dashboard access. Preserve owner authorization on connector writes.

PostgreSQL and administration must bind to loopback. Public HTTPS access for
external integrations is separate from private device-network dashboard access.
Tailscale Serve and Funnel are candidates; neither is installed or activated yet.
Funnel is publicly reachable and still requires application authentication.

## Current data evidence

The authenticated cloud snapshot named source-backup-http.aosvaultbak has SHA256
c40d508c8455c8beebb7c4cd672fc7f1bddc04f86dded68f083c2129913ca89f.
It matches the October 23, 2026 daily cloud backup (210365112 bytes).
It contains 42 tables, 2100 events, 1336 coach actions, 6154 outbox records,
290 vault documents, 1023 vault revisions, 227 private memory documents and
21 XP entries. Snapshot time is 00:00 UTC, 05:00 Asia/Karachi.
These are restore-source counts, not current production counts.

Both retained historical Telegram inbound items are blocked in that snapshot.
Later changes, approvals, policy revisions and personal records are unverified.
Daily local backup dates in November must not be treated as production freshness;
they back up a separate local SQLite database last modified in October.

An isolated PostgreSQL 17.11 restore on November 2 verified all 42 tables and
14866 rows with exact typed readback. The test schema rollback was verified and
the isolated server stopped. The protected test directory remains outside Git.
No production API or worker was started.

The portable source passed 130 focused Python tests; 9 PostgreSQL-specific cases
were skipped in that provider-denied suite. The complete-backup PostgreSQL restore
was checked separately. A missing shared-helper dependency found during initial
test collection was included in the portable snapshot; application code was not
rewritten. Credential scans against the locally available secret values passed.

The retained Railway PostgreSQL volume is READY, approximately 477.57 MB, not
marked for deletion in the inspected API response. Offline file access is refused
until PostgreSQL has an active deployment. The owner approved switching the
workspace to its $0 Free plan and temporarily running only PostgreSQL for export.
The plan switch was verified as FREE. Railway unexpectedly resumed the old API
and worker as part of that switch; both were promptly stopped and their offline
state independently checked. New scheduler/action metadata may have been created
during that brief resumption; do not treat those timestamps as owner activity.
Read-only database metadata confirms 2484 events, with the latest event created
October 29 at 11:32 UTC, so the newer database must be recovered before activation.
Full exports inside the Free container failed with disk-space exhaustion and
killed database backends. The owner subsequently approved a temporary
password-protected, verified-TLS database endpoint solely for export, with removal
and independent removal verification immediately afterwards. Endpoint attempts
are recorded outside Git; no completed newer backup has yet been verified.
Do not activate application services merely because the plan was changed.

The copied dashboard connector checks passed 60 contract checks (82 tools),
8 journal connector checks and 6 digital-duration checks. These are local tests,
not live connector availability or remote access verification.

## Safe recovery order

1. Identify the newest authoritative encrypted snapshot and matching keys.
2. Authenticate the complete archive and its footer/checksum.
3. Restore into a new isolated PostgreSQL database and compare exact rows.
4. Verify finance, XP, journal and attachment integrity without personal writes.
5. Resolve missing-history decisions before enabling a replacement worker.
6. Preserve existing blocked intakes and review pending deliveries before startup.
7. Start API and worker only under an agreed prospective activation boundary.
8. Update external URLs and verify authentication, receipts and independent access.

Never enable an old local database merely to make a health check pass. Never
automatically replay queues after restoring an old backup. Keep the retired
Windows Obsidian writer and deleted Codex monitoring automations disabled.

## Backup handling

Core/tools/backup_v2.py supports encrypted local archives; Core/tools/restore_v2.py
authenticates and verifies their manifest in a separate destination. Production
cloud row streams use Core/ahsan_os/services/stream_backup.py and preserve typed
values and an authenticated completeness footer. These formats are distinct.

Do not include keys in the same repository as encrypted backups. Select an
owner-approved off-machine destination before scheduling uploads. The existing
Google backup credential currently requires fresh authorization.

## Deployment acceptance still pending

Newer database recovery, an isolated restore comparison, desktop production
services, a trusted dashboard authentication gateway, restart recovery, a stable
HTTPS endpoint, connector endpoint update, Telegram webhook update, remote-device
acceptance and scheduled off-machine backups remain unverified.
