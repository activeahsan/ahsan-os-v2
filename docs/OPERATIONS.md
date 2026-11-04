# Desktop hosting and recovery

## Current state — November 3, 2026

### Dashboard feedback release — November 4

Build dashboard-feedback-v1-20261104 is live on desktop Core. Private Site source
afa28ef1f47eec024d46d11b9b341bf3ee6c44a4 published successfully, deployment
appgdep_6aeb1f79f06c819198b6df080d14cb33; same audience, MCP and environment
revision 4. Rollback source is production/before-dashboard-feedback-20261104/source.tar.
Revert source and restart normally if necessary; preserve current data, generated
note revisions, delivery receipts, credentials and activation boundary. No migration.

Findings/fixes tied to the owner's nine comments:
- Commitments actions now have matching button styles, 12px spacing and responsive
  wrapping; widgets align to content rather than stretching entire rows.
- HealthySync was receiving historical steps through November 3, but no November 4
  daily step total had arrived at verification. The owner reported 737 on Apple
  Health; that debug comparison was NOT inserted as synthetic device evidence.
  The phone's retained queue fell from 220/219 to 199 to 187. Its old network
  warning does not establish a current outage; the owner said it was repaired.
  Latest uploads continued. Leave unknowns unknown until a daily total arrives.
- The chart's option identity omitted its device partition even though grouping
  included it. Fixed exact keys/points. Equivalent daily Apple Health quantities
  (steps, energy, walking/running distance, flights) now have a current+historical
  display line for matching units, preferring current apple_health on overlapping
  days, never summing exporters. Sleep/devices and incompatible units remain split.
  Original source IDs, partitions, revisions and historical values are preserved;
  legacy exporter names are presentation history, not live integration failures.
- Core baselines now separate partitions too. Trends preserve a last successful
  snapshot on refresh failure. Hosted logs showed 15-second upstream timeouts on
  read routes; current loopback reads were tens of milliseconds. Added one bounded
  retry for GETs only, never connector POST reads/approvals/writes. This is
  resilience, not proof every Funnel/network interruption is permanently fixed.
- HealthySync ingestion performed synchronous SQL/encryption on the async request
  loop. Large backfills could block unrelated dashboard/status requests. The
  transaction now runs in the threadpool; a concurrency test proves /healthz
  remains responsive while ingestion waits. Existing atomicity/idempotency remain.
  Content-free processing_ms is retained in HealthySync connection diagnostics.
- HealthySync did not queue the existing Sheets/notebook projections. Added
  idempotent projection delivery for actual candidates only. Multi-day export
  projection now resolves Metric dates, not only the export Event date; Sheets
  dedup fallback also binds day. Eleven current source events had missing paths:
  all 33 new jobs completed; latest independent Sheets readback found 87 HealthySync rows,
  including November 4. No old job was replayed or retried.
- Generated notebook metrics now label their actual measurement dates. The
  explicit --date-labels helper queues versioned generated-section repairs for
  current HealthySync evidence, without rewriting originals or ordinary prose.
  Online receipt and named-device acknowledgement remain separate. Latest notebook
  acknowledgement was cursor 1220 against server cursor 1332; local Obsidian
  download is not yet verified caught up. Do not equate projection with device receipt.
- Calendar defaults to active records, newest creation first. Completed/cancelled
  items are collapsed and retained, with historical evidence/control access.
- Daily XP labels now explain Completed work, Results achieved, Exercise &
  recovery, and Reflection. Bars replace opaque gauges. Lifetime XP shows level,
  rank and next milestones. Existing ledger/caps/awards are unchanged. The personal
  E/D/C/B/A/S milestones are custom levels 1/10/25/50/75/100, NOT canonical Solo
  Leveling rules. Level still equals 1+floor(lifetime XP/100). No penalties,
  duplicate XP, purchases or spending rewards. Sources inspected:
  https://guide.netmarble.com/sololv/83 and
  https://doc.sololeveling.space/user-guide/score . Licensed games use differing
  systems; their currency/collection/random-box mechanics were not imported.
- Coach/Insights had zero saved AnalysisRun/Insight/Regime records; emptiness did
  not establish no patterns. A read-only evidence brief now exposes up to 12
  exact-source/unit/device comparisons of latest two observed days with evidence,
  gaps and approved review references. These are facts, not statistical patterns,
  diagnoses or causes. Circumstances explain their purpose; owner approval still
  gates canonical changes. No paid model or unattended ChatGPT automation enabled.
- Google Drive and Sheets passed real read checks. Drive's stale badge reflected
  the old backup-upload timestamp. New owner-authenticated Check access performs
  provider reads, retains separate access_checked_at/readable metadata and keeps
  last_success_at unchanged. Current status is connected; this is not a new backup.

Validation: 103 provider-denied Python tests passed, 3 PostgreSQL-specific cases
skipped; 14 chart/rank/read-retry tests, 16 link contracts, 76 connector mappings,
TypeScript and production build passed. An initial command referenced a nonexistent
test filename and ran no tests; the corrected consolidated suite above passed.
Public and loopback authenticated reads passed after normal scheduled-task restart;
anonymous requests remained 401, both historical blocked intakes stayed blocked,
XP entries stayed 22, and migration stayed 0014. New Events are real phone uploads;
new vault versions are approved generated projections/date labels, not fake journals.
Calendar/pulse connector approval regressions passed in isolation; no synthetic
personal commitments/ratings/calendar events were created live to demonstrate them.
Browser QA failed to initialize its runtime (kernel-assets path missing); do not
claim visual acceptance. The owner should review the published layout.

Remaining: today's step snapshot/phone queue completion, natural scheduled reminder
and real Assistant-to-device acceptance. HealthySync's public APIClient uses a
20-second timeout and sequential durable batches; the desktop cannot remotely
force the iPhone queue to drain or read HealthKit. Do not clear its queue, fabricate
totals, reinstall the app, weaken privacy or expand health collection as a shortcut.

### Notification delivery repair — November 4

Current Core build: notification-delivery-v1-20261104. Bot API reads verified
the pinned owner/private destination and recent routine messages with no owner
mention. The old send path used allowed_mentions.parse=[] on every message.
This prevented targeted pings; it did not prove which phone/account setting
was responsible for each missed alert. Discord/iOS settings remain separate.

Routine guild reminders now prefix only the pinned owner mention and explicitly
allow only that user. Everyone/role/other-user mentions remain disabled, as do
reply-author pings. Normal conversational replies remain non-pinging. Longer
routine text stays exact inside one embed with the owner mention in content;
there is still one physical message per reserved routine envelope. No silent
notification flag is set. Canonical scheduling, quiet hours, completion controls,
uncertain-result handling, daily cap and prayer settings were not changed.

The owner closed desktop Discord and locked the iPhone for one coordinated,
non-sensitive test. Discord accepted it; an independent message read verified
the exact owner mention, correct private destination and no suppression flag.
The owner explicitly confirmed receiving the phone alert. The protected local
phone-acceptance-20261104.json records those separate stages. The test creates
no canonical events, XP, check-ins, journals or transactions. Its helper claims
an exclusive attempt file before sending and refuses a repeat/uncertain resend.
This validates this phone/configuration once, not guaranteed future OS delivery
or every natural scheduled workflow/button. Discord desktop activity and phone
notification/Focus settings may still affect delivery. Do not weaken settings
across unrelated servers or use private user-token APIs to bypass them.

Today showed zero commitments because Core really had zero active commitments,
not because the frontend lost them. The conversation buttons now open the
approved ChatGPT conversation/home; a separate reminders link is derived from
the configured provider/destination. Added assistant_url, notification_channel
and nullable notification_url fields are additive; legacy telegram_url remains
for older clients only. Missing optional ratings no longer claim an unanswered
check-in. Obsolete channel wording was corrected in Today, calendar, circumstance,
prayer, help, recall and privacy text without deleting legacy data/code. Activity
already distinguishes Sync now, Refresh view and phone imports; its existing
freshness/lag limitations were not hidden or rewritten as fresh data.

Validation: 89 provider-denied Python checks passed, 3 existing PostgreSQL-only
cases skipped; 16 website link/source-contract checks, 76 connector mappings,
TypeScript and production build passed. Public and loopback authenticated reads
passed after normal scheduled-task restart; anonymous access remained 401.
Events 2549, XP 22, vault documents/revisions 295/1220 and migration 0014 stayed
unchanged; both historical blocked Telegram intakes remain blocked. All four
supervised services (API/worker/Discord/digital) are running. Browser visual QA
was not performed; source-contract/build checks are not visual acceptance.

Private Site source 402d7d0ef533f9aca43f39614c0db66809b568b1 deployed successfully,
deployment appgdep_6aeae8cb4fc08191804b7054376497b2, MCP retained, environment
revision 4 unchanged. Rollback source is protected under
production/before-notification-delivery-20261104/source.tar. Revert only this
source increment and restart normally if necessary; preserve current data/config,
activation boundary and receipts. Never restore the retired writer or replay jobs.

Channel recommendation: keep repaired Discord. No platform/network migration,
paid service, VPN change or new permission is needed for the accepted test.

| Option | Cost and privacy | iPhone/control fit | Migration requirement |
|---|---|---|---|
| Discord | Existing free bot/private channel; provider can process messages, not end-to-end encrypted | Owner mention + existing buttons; phone test passed. Account/device settings can suppress push | None; recommended |
| Telegram | Standard bot path needs no paid plan; HTTPS bot token; bot conversations are not end-to-end encrypted | Existing owner controls and Open ChatGPT supported; current phone/network acceptance untested | Explicit provider cutover after reconciliation, no dual delivery |
| ntfy | Free software/self-hosting; anonymous public topics are bearer-like secrets, not owner ACLs. Private self-host requires access controls | iOS instant push still depends on upstream APNs relay; URL actions possible, exact owner-authorized snooze/dismiss need adapter/device validation | New app/server/credentials and scoped control adapter; not a drop-in |
| Pushover | $4.99 one-time iOS license after 30-day trial, no individual subscription; 10,000 API messages/month free; application/user keys required | iOS push and URL link; emergency acknowledgement receipts differ from canonical completion; snooze/dismiss need authenticated web controls | Owner cost approval + new adapter; not selected |

Research (official, November 4):
- Discord mentions/push caveats: https://docs.discord.com/developers/resources/message#allowed-mentions-object
- Discord mobile/server settings: https://support.discord.com/hc/en-us/articles/218892547--Mobile-Notifications-Settings-101
- Telegram buttons: https://core.telegram.org/bots/api#inlinekeyboardbutton
- ntfy iOS relay/access controls: https://docs.ntfy.sh/config/#ios-instant-notifications
- ntfy actions/free hosted topic privacy: https://docs.ntfy.sh/publish/ and https://ntfy.sh/
- Pushover license/API quotas: https://pushover.net/licensing and https://pushover.net/api
- VPN coexistence: https://tailscale.com/docs/reference/faq/other-vpns

One read-only desktop sample reached Telegram's API origin (HTTP 302, about
3.6 seconds), Discord gateway discovery (200, about 0.15 seconds), and Core
HTTPS health (200). No active Proton process/adapter was observed. An origin
response does not prove Telegram send/getUpdates reliability or phone access.
The phone independently needs a working route to Telegram; PC VPN cannot supply
that for it. If a VPN is needed, that route must remain available when the worker
sends; disconnects can cause delays/failures, and expiry/uncertainty rules still
apply. No VPN speed comparison was performed. Other VPNs can conflict with
Tailscale routing/firewalls; do not promise no impact or change networking
without separate approval. Apple documentation fetches were rate-limited (429);
no iPhone settings were independently inspected or silently changed.

### Assistant handoff — November 4

Read `docs/ASSISTANT_HANDOFF.md` for the copyable existing-ChatGPT handoff.
Connector instructions 1.1.0 correct the retired Telegram/cloud wording and
describe coaching_context, approved separate review saves, quest acceptance,
Obsidian protections and desktop availability. Same Site/plugin identity and
owner-only access; no new tools, permissions or canonical data changes in this
instruction-only update. There are 86 workspace tool definitions plus four
legacy pilot read tools, not 86 total MCP tools. Older sections below are
time-stamped inspection snapshots; the later device acceptance update supersedes
the earlier unpaired status. This chat's cached catalog still needs refresh
before claiming authenticated use of the four new coaching/quest tools.
Instruction update published as Site version 40, source
c7fd0c495f01e548354e25de7e66aa83df60dc6d, deployment
appgdep_6aea68dde3248191882f5043f70f2110 succeeded with MCP enabled and
environment revision 4. Checks: TypeScript/build, 76 workspace mappings,
8 journal mappings and 25 isolated pilot checks passed; authenticated connector
notification read succeeded after publication. No data/configuration mutation.

### Coaching loop release — November 4

Core build: coaching-loop-v1-20261104. The owner-private dashboard now includes
an approved quest board inside Recorded Progress, and the connector defines
coaching_context, quests, preview_coaching_review_save and preview_quest_change
(86 tools in the tested catalog). Existing Plus ChatGPT provides reasoning;
paid API inference remains disabled. No second chatbot or autonomous review model.

coaching_context returns owner-scoped current metric pages with encrypted cursors
bound to evidence fingerprints, exact source/unit/partition series, descriptive
observed highs, field-wise ratings, journal references, frozen report revisions
and approved analysis document references. Preceding measured sleep is separate
from preceding self-report; Time in Bed is never a substitute. Bounded personal
context excerpts declare possible truncation. For at most 31 dates, retained
minimized activity is overlap-resolved into gross device-state time, adjacent
foreground switching, estimated returns and longest same-app/domain block.
Idle/excluded/conflicting intervals break blocks; no names, intentions or diagnoses
are inferred. Larger activity windows explicitly require smaller reads. Journals,
finance and full domain inventories remain separate authenticated reads when relevant.

Quests are encrypted versioned CoachAction records with immutable history and
the existing exact preview/fingerprint/permission/receipt confirmation. A maximum
of one active main and two active side quests overlap any Karachi local day.
Targets specify one exact metric/source/unit/partition and a <=31-day expiry.
Completion requires approved current evidence meeting the unchanged accepted
target; expired quests are not newly actionable. No quest creates a duplicate
activity or XP entry. Levels are 1+floor(lifetime XP/100); existing award rules,
category caps and ledger remain unchanged. Rest/missing logs incur no penalty.
Accepted quests are included in check-in context, not a new notification stream.

Report presentation now uses Wins; What needs attention; Patterns and possible
explanations; Biggest bottleneck; Next week's experiment; Evidence and gaps.
All numbers still come from the frozen revision. Unequal-length report windows
are not compared. New publications enqueue an idempotent, protected Markdown
mirror; a failed notebook copy cannot roll back publication. Existing Discord
publication deduplication, Sunday-Saturday weeks and Sunday 08:00 Karachi remain.
An explicit release helper copied only the latest published October 25-31 review:
job 465328ec-7ca7-42be-862c-5b343349618c completed, document revision 1/cursor 1220.
No extra notification or historical queue replay occurred. ChatGPT analyses save
as separate approved notes under 06 Reviews/Assistant, without changing report input.

Obsidian 1.13.7 is installed under LocalAppData/Programs/Obsidian. The dedicated
F:\Ahsan OS\Notes notebook contains the updated Ahsan OS Sync plugin; directory
access is restricted to this Windows owner and SYSTEM. Its HTTPS address is
configurable; changing host requires local disconnect before credentials can be
sent elsewhere. SecretStorage retains tokens and encrypted sync state. Ordinary
notes sync both ways; generated reports, evidence/system files and financial
paths reject ordinary device edits. Journal replacements need exact local review
and confirmation, keep stable components/revisions and update registered recall.
Conflicts preserve all versions. Obsidian must be open for its plugin to sync.

prepare_notebook.py refuses nonempty destinations and preserves old registrations
and their original map under production/before-notebook-20261104. Only the clean
notebook is marked to reopen; the legacy private tree is not a notes workspace.
pair_notebook.py displays/copies a ten-minute one-use pairing code locally; do not
send codes/tokens to chat. The desktop notebook was opened, but pairing, its first
download and phone sync were NOT observed at the release check (zero local notes).
The old writer and 217 retained October 25-29 blocked vault jobs stay untouched.

Verification: 112 provider-denied Python checks passed, 3 PostgreSQL-specific
cases skipped in that suite. A separate real PostgreSQL concurrent-quest race
passed in a new random schema of the dedicated loopback ahsan_repair_synthetic
database; the test schema was dropped by the fixture, not production tables.
Seven Obsidian restart/conflict tests, 68 connector transport checks and 8 journal
connector checks passed. TypeScript and production build passed. Hosted publication
source 5f2b122b206430c256a1cd045ba79f490feefd7f (including receipt-before-retry
handling on the quest board) retained owner-only access, MCP and environment
revision 4. Public/loopback reads
for quests, coaching_context, finance, journals and notifications returned 200;
anonymous reads remained denied. The existing authenticated connector notification
read also succeeded. Four new tool definitions are tested/published, but this chat's
cached tool catalog has not exposed them yet; do not claim a real owner tool call
until refreshed. A service-only Site probe correctly failed without visitor identity;
no identity headers or consent were forged. Browser visual QA remains unverified.

No synthetic production quests/journals/transactions or test notifications were
created. Events remain 2549, XP entries 22, attachments zero and migration 0014.
Vault documents/revisions increased only by the genuine published-review mirror,
from 294/1219 to 295/1220. Both historical blocked inbound items remain blocked.
No reminders, prayer preferences, spending ceiling or collection scope changed.
Source rollback archive is production/before-notebook-20261104/source-before-coaching.tar.
To roll back, stop the host and revert these code changes; preserve the current
database, note revisions, device records and receipts. Disable only the new plugin
if necessary; never restore the retired writer or replay historical queues. The
old Obsidian registration map is retained, not automatically restored over edits.

Device acceptance update: November 4 at 03:26 Karachi, the owner paired the new
Notes notebook. Independent read-only verification found its fresh device receipt
acknowledged cursor 1220/1220. All 293 non-archived documents exist locally and
match Core's UTF-8 text exactly, including the published weekly-review mirror.
The first text-mode comparison normalized Windows line endings; a byte-preserving
UTF-8 comparison confirmed zero actual differences. Two archived documents were
correctly excluded. No records were rewritten to obtain this result. Desktop
download is verified; iPhone download and a real owner editing round-trip remain
separate acceptance checks.

### Connections check — November 4

Vault clarification: the encrypted vault is still the canonical document store
used by journal original/summary persistence, revisions and authorized historical
recall. It now lives in desktop PostgreSQL, not an Obsidian application window.
Obsidian was not running during inspection; its remembered local workspace and
files remain, but its legacy writer stays disabled. No new device was paired.

All 294 current document revisions passed authenticated decryption/checksum
verification without exporting text or changing data. Storage is 261567084 bytes
of the 1 GiB quota, with no open conflicts. The active paired device last contacted
Core October 26 and acknowledged cursor 1219/1219; this is not fresh device sync.
There are 217 retained blocked Obsidian-target jobs created October 25–29; none
were replayed or modified. No post-cutover pending/blocked vault jobs were found.

The old Connections freshness calculation treated time since the last successful
write as a heartbeat. The new owner-scoped read-only readiness projection checks
configuration, capacity and the latest current revision's authenticated ciphertext.
It keeps last-write timestamps unchanged, explicitly leaves device sync unverified,
and preserves unrelated errors. Quota, corruption, disabled storage and other-owner
cases cannot appear healthy. 29 focused vault/visibility/processing tests passed.
Core was restarted normally and public authenticated readback verified storage
healthy with preserved canonical counts. This is not evidence of a new journal
save, an Obsidian download or historical-queue recovery.

The Connections API now omits retired Windows-writer/Obsidian and replaced
Telegram entries without deleting their durable history. PulsHealth is hidden
only after a successful HealthySync receipt and matching Apple Health transport;
configuration alone does not establish replacement. Active Google authorization
errors and stale vault freshness remain visible. The dashboard uses HealthySync
instructions and labels the running local worker as Desktop worker.

Actual phone backfill has now been accepted: 65 HealthySync upload receipts,
with daily quantity evidence through November 3 and heart-rate evidence into
November 4. This supersedes the receiver-only handoff below; missing sleep
stages/workouts are still unknown. Five November 3 reminder slots have sent
receipts; November 4 slots are scheduled. No post-cutover failed/blocked/retry
outbox rows were found. These receipts do not establish phone push acceptance.

Four connection-visibility regressions and nine existing health/no-paid-AI tests
passed. Core restarted through its existing scheduled task; public authenticated
finance/journal/notification reads and anonymous rejection passed. Counts remained
2549 events, 22 XP, 294 vault documents, 1219 revisions, migration 0014; both
historical blocked intakes stayed untouched. No schedules or credentials changed.

Google reconnect initially returned redirect_uri_mismatch. The owner registered
https://desktop-839el8q.tailbb46be.ts.net/oauth/google/callback on the existing
Google OAuth client and reconnected successfully. Independent read-only requests
then returned 200 for the configured spreadsheet, Drive files and calendar list;
the existing Ahsan OS calendar was found. The blank configured calendar ID is
intentional: the connector discovers that named calendar. No provider writes or
backup uploads were triggered by verification. Google Drive backup remains
enabled in recovered configuration; the owner-selected local recovery backup
also continues independently. Cloud vault capacity is repaired, not fresh-sync
verified. Both retained blocked Telegram intakes remain untouched.

The private Site cleanup published successfully, source
73ecba371c349986319dafc9ea1ced88c0c132a7, environment revision 4, MCP retained.
Browser visual QA was unavailable because the browser-control runtime could not
initialize; TypeScript and the production build passed instead.

### HealthySync receiver

HealthySync (App Store app 6776575569, Yash Garg) replaces the paid full-history
PulsHealth route without a second health backend. Configure its Custom backend
to the desktop HTTPS base address, NOT hosted storage. Its native request path is
POST /api/apple-health/sync, schema 1/2; contract inspected in megabyte0x/healthykit
backend/schemas.py and HealthSync/Services/APIClient.swift on November 3.
GET /api/apple-health/status is a non-mutating, health-token-only readiness check.

connect_healthysync.py --manifest <host.json> --prepare-only creates/reuses a
separate HEALTHYSYNC_INGEST_SECRET in encrypted API/worker configuration. It keeps
the old encrypted config in before-healthysync-runtime-config.bin. Restart the
desktop host after first preparation. Without --prepare-only it opens a local
masked field and token-only QR; never send that screen/QR to chat. QR display uses
optional qrcode/Pillow packages; Tk's copy button remains usable without them.
The new token cannot access Core reads, connector writes, finance or journals.
First valid upload pins its device; another device requires a reviewed pairing.

The receiver stores health values through existing Events/Metrics and HealthObservation
services, with encrypted daily rollups and content-free retry/deletion receipts.
No migration, second ledger, model call or notification-policy change is required.
22 existing quantity types, source-separated sleep stages and numerical workout
summaries are supported. GPS, waveforms, clinical/reproductive types and arbitrary
source metadata are excluded, counted as ignored_by_policy rather than archived.
This is not a full raw Apple Health archive. Expand data scope only by owner choice.

Use Daily summaries for historical backfill. Cumulative metrics such as steps need
HealthKit daily statistics: overlapping raw phone/watch samples are never summed
into an authoritative total. Raw changes after a snapshot leave it unchanged and
increment awaiting_snapshot until a fresh daily summary. Deletion invalidates an
affected quantity rollup until refreshed, not a guessed subtraction or zero.
Sleep UUIDs share the existing deduplication path; workout summaries are recomputed
from encrypted, minimal records. Older exports cannot overwrite newer receipts.
Missing energy/distance and unavailable phone evidence remain unknown.

Run verify_healthysync.py <host.json> for public authenticated status/scope checks.
It writes no synthetic production measurements. Device acceptance still requires
the owner to install HealthySync, select Custom backend BEFORE granting Health
access/starting sync, enter the locally shown token and run Sync last 24 hours.
Do not claim actual phone delivery from server readiness. Backfill may need the
phone unlocked/app open, and iOS background timing is not guaranteed.
The initial receiver release passed 27 provider-denied tests across the new
adapter, old PulsHealth path, morning context, reports, no-paid-AI mode and manual
activity sync. HTTPS readiness and health-token isolation passed after restart;
finance/journal/notification reads still returned 200. Existing event/XP/vault
counts and both retained blocked items remained unchanged. No real phone upload
had yet occurred at this handoff; server readiness is not phone acceptance.

Rollback: disable/remove only HEALTHYSYNC_INGEST_SECRET in API/worker config and
restart; keep all canonical records and existing healthy services. Revert the
additive source routes if needed, not the database. Never replay historic queues.

### Evening sync repair

The digital uploader had stopped at 13:33 Karachi while ActivityWatch continued.
It was restarted with its existing pairing, consent, cursor and encrypted buffer.
Retained eligible intervals caught up; today's God of War evidence was observed.
The desktop supervisor now manages its single-instance process as `digital`, using
the installed bridge in LocalAppData. Its obsolete separate Run entry was removed;
no notification schedule, collection policy, privacy exclusion or idle threshold changed.
The normal minute cadence and 10–15 minute finalized-interval lag remain.

The private Site now provides **Sync now** alongside **Refresh view** in Digital
Activity. Sync requests are authenticated, owner/device-scoped, coalesced within
60 seconds and cannot resume paused/revoked collection. The collector returns the
request identity and actual interval boundary; an offline collector remains pending.
A real request was acknowledged `caught_up` within the normal minute cycle.
It cannot force an iPhone upload. Phone data still needs the owner's existing flow.

The configured OpenAI key returned 401/invalid_api_key on a nonbillable model
access check; the application allowance was not exhausted. The owner declined
further API spending. API/worker now have OPENAI_API_ENABLED=false and an empty
OPENAI_API_KEY. Provider construction and usage reservations fail closed in that
mode. The $5 safety ceiling and model choice remain unchanged for any later
explicit reauthorization. Discord reminders and deterministic controls remain;
intelligent conversations/reviews use the existing owner-private ChatGPT connector.
Voice transcription and free-form Discord AI interpretation are not restored by
this change. Do not pretend a Plus subscription is an API credential or reuse
ChatGPT browser cookies. Official subscription-based inference requires separate
eligible client registration and consent; this private app's eligibility is unverified.

The local encrypted vault was using 261567084 of 262144000 bytes. Its bounded
desktop quota is now 1073741824 bytes after verifying disk headroom. No documents,
revisions, keys or historical queue items were deleted or retried. Only the obsolete
quota alarm was marked configured with sync_verified=false; its historical last
success was not advanced. This is capacity repair, not proof of external sync.

Retired Telegram/Windows-writer/Obsidian connection receipts remain in the database,
but the dashboard separates them from active services. Apple Health/PulsHealth
last succeeded October 29; fresh phone delivery is pending. Google Calendar/Sheets
require owner authorization. Their configured callback already uses the desktop
HTTPS origin. Reconnect through Connections; if Google rejects the callback, register
that exact URI in the existing OAuth client, without expanding scopes.

Focused provider-denied checks: 51 passed, one PostgreSQL-specific case skipped.
Frontend TypeScript and production build passed. Core restart and authenticated
public finance/journal/notification reads passed; two blocked historical intakes,
canonical event/XP/vault counts and migration 0014 stayed unchanged. Private Site
publication succeeded at version 36, environment revision 4; source commit
7a183f6068f580c9760169b25971f6c041d8b9f1. Phone acceptance remains separate.

Rollback configuration/source copies are protected under production/
before-sync-repair-20261103. Stop the host before restoring config/manifest/bridge;
preserve the current database and all receipts. Do not replay old queues, start a
second worker, or re-enable paid API use without the owner's explicit choice.

The owner moved project storage to F:\Ahsan OS (NTFS, separate physical disk from
C:). Active source is F:\Ahsan OS\Repository. Protected runtime is
F:\Ahsan OS\Private\DesktopHost\production; PostgreSQL binaries are under
F:\Ahsan OS\Tools\PostgreSQL17\bin. Both scheduled tasks use these F: paths.
The old Desktop/Ahsan OS and Documents/ChatGPT/OS 2/AhsanOS locations are
compatibility junctions. Do not create independent production copies there.
Original pre-move safety copies remain on C: under names ending
.before-drive-F-20261103 because automatic cleanup was blocked. They are inactive,
not deleted. Do not circumvent that restriction with a different deletion method.
Backups links to Private/DesktopHost/production/backups. Chats holds local
visible-message snapshots and available attachments, not live app databases.
Shared Windows installations (Python/Tailscale/Discord) retain normal locations.

The stopped database/private copy matched SHA256 for 3729 critical files
(1870043501 bytes), and 540 source files matched. Seven focused export/path/
backup tests passed. Journal, finance, XP and both retained blocked intakes
passed unchanged readback after relocation; local/public reads and authenticated
connector status succeeded. No cutover timestamp or notification policy changed.

Core and restored PostgreSQL run on this Windows desktop. The existing hosted
owner-private dashboard and connector use https://desktop-839el8q.tailbb46be.ts.net
as their backend. The dashboard address remains unchanged. Website version 35
was redeployed with only AHSAN_CORE_URL changed (environment revision 4).
Owner-only access and other secrets were preserved. An authenticated connector
notification-status read succeeded through the externally hosted Site.

The newer Railway archive has SHA256
9698b7fc97a6c6be4ec8fe6feecb99604a5b43a6e7217b1df4df49df4cf2c257.
All 42 tables and 19727 rows passed isolated rollback restoration and independent
committed readback. Migration: 0014_journal_attachments. Counts: 2484 events,
22 XP entries, 294 vault documents, 1219 vault revisions and zero attachments.
Latest event creation in the source is October 29 at 11:32 UTC, not the export date.
Both historical blocked Telegram inbound items remain blocked and untouched.
The temporary public database endpoint was removed and independently verified.
Railway API/worker remain offline; PostgreSQL was last SLEEPING. No resources
or source databases were deleted.

The owner has changed the notification channel to Discord. Bot ownership and its
encrypted token are verified. Discord rejected owner-to-bot DMs, so the owner
approved a locked #accountability channel in their Ahsan OS server. Readback
verified the server owner, @everyone visibility denial and explicit bot access;
no Administrator permission is granted. Only the verified owner in that exact
channel is accepted. Message Content Intent is required; Presence and Members
intents remain off. Every send and incoming execution rechecks channel privacy.
The actual owner /help and its Discord reply passed, with canonical events and XP
unchanged. The worker activated prospectively November 3 at 17:08:50 Asia/Karachi.
Fresh readback shows cloud_worker healthy, Discord connected and the authenticated
hosted connector reporting enabled=true, channel=discord and future delivery
slots. Missed morning slots were not queued. Do not activate Telegram or replay
old queues. Mobile push, actual scheduled follow-ups/buttons and voice acceptance
remain real-use checks; isolated tests are not evidence of phone acceptance.

Discord reuses Core's encrypted outbox and exact preview/confirmation controls.
Legacy internal target names such as telegram and DISCORD_DM_CHANNEL_ID remain
for compatibility; the configured physical channel and new record provenance
are Discord. Guild destinations additionally require DISCORD_GUILD_ID. Changing
provider blocks old provider-bound jobs instead of rerouting them. Routine
envelopes use one physical Discord message (longer text uses an embed), retaining
the shared daily cap. Unknown delivery outcomes are blocked for receipt review.
General file attachments are not silently read or saved; supported voice notes
are fetched only from the pinned owner's message with bounded downloads.

bind_discord_private_channel.py verifies an already-created private channel before
changing encrypted destination configuration. verify_discord_help.py can process
one exact recent owner-sent /help and its reply while the worker is paused; it
never starts maintenance or drains unrelated queues. Inspect receipts after any
uncertain result; never blindly resend. These helpers print only safe metadata.

Runtime state is outside Git, in F:\Ahsan OS\Private\DesktopHost\production.
The directory is restricted to this Windows user and SYSTEM. host.json contains
paths/ports; configuration is encrypted in runtime-config.bin. Keep its matching
host-encryption.key private and independently recoverable.

Use deploy/windows/Manage.ps1 with -Manifest pointing at host.json and -Action
Start, Stop, Restart, Status or Backup. Start is a request, not a readiness receipt.
InstallBackup registers AhsanOS-DesktopBackup daily at 03:00 Asia/Karachi. It uses
windowless Python, runs only while this Windows user is signed in, retries twice
at 15-minute intervals, skips concurrent runs, and starts missed runs when
available. It does not wake the PC, upload files or delete old backups. Task
Scheduler's last result and production/backup-status.json are the status sources;
last_success identifies an authenticated complete archive even after a later
failed attempt. .partial files are incomplete and must never be restored.
verify_host.py checks authenticated reads and anonymous rejection without printing
personal content. AhsanOS-DesktopHost starts after Windows sign-in, not before it,
and retries controller failures. API/worker child failures restart automatically.
The current controller was started through the Running Windows scheduled task,
using windowless Python, not through a chat-owned terminal. Closing Codex/ChatGPT
is not required for operation; the host still requires Windows sign-in and uptime.
PostgreSQL start/status/stop subprocesses also use CREATE_NO_WINDOW on Windows;
the hidden supervisor must not spawn a visible pg_ctl console. This setting has
a provider-denied regression test and was applied through a graceful restart.
A Windows job prevents orphan children after a controller crash; restart verifies
the exact PostgreSQL directory before adopting it. Normal restart passed; a full
Windows reboot has not been tested. PostgreSQL and API listen only on loopback;
HTTPS Funnel retains Core authentication and does not expose database TCP.

Keep WORKER_JOBS_NOT_BEFORE: old outbox items remain intact but cannot execute or
block new inbound messages. The eventual notification cutover must be prospective
and identical on API/worker, skip expired slots and not replay old report alerts.
Do not reset the active cutover or rerun activation without a reviewed reason. Existing
policies, quiet hours, the 15-routine-message cap and canonical approval remain.

The original deployment's environment name is staging and deliberately selects
its staging bot token. Renaming it production selects an absent Telegram token;
preserve this setting rather than changing the live bot identity accidentally.

The installed Digital Activity bridge now targets the new HTTPS backend while
retaining its DPAPI token, buffer, consent and policy. New installer ZIPs inject
the configured Core URL. Verify heartbeat/upload separately from process startup.
The retired Windows writer and legacy supervisor/sync tasks remain disabled.
Device health/Obsidian configurations may still need the new server URL; do not
rotate credentials or claim device delivery from server readback alone.

Focused tests passed (49 passed, 3 skipped in the process/backup/accountability
suite; subsequent boundary/report-guard and Digital Activity checks also passed).
Finance, notification status, check-in context and journal-list reads returned
200 over loopback and HTTPS. The portable frontend build passed using the frozen
lock and existing pnpm cache. No synthetic personal records were posted.

For another Windows PC, clone the private repository, run Setup.ps1, recover a
complete encrypted archive and matching keys/config outside Git, run
verify_recovery.py, then prepare_database.py into a NEW protected destination.
Configure paths with configure_host.py. Stop the old host before starting another;
update the existing hosted Site's backend URL and redeploy its saved version.
Verify providers before enabling one worker. Never replay old approvals/queues.

Backup writes encrypted authenticated streams under the runtime backups folder.
The first desktop backup (SHA256
69c4eb0b7ede96c1bc84f123ffef6614c0dc44b9c8aafd6dde3e36a8a95a6ef3)
passed a separate PostgreSQL restore: 42 tables, 19799 rows, exact readback and
test-schema rollback verified. This copy is still on this PC, not off-machine.
The first AhsanOS-DesktopBackup scheduled-task run completed November 3 at
17:30:36 Asia/Karachi (Task Scheduler result 0). Its archive SHA256 is
de7adad7ddd2e13241fdf5ffe3b52d5dafd4cee7c476eb86e52ad14b3793fe03:
42 tables, 20918 rows, 280937154 bytes. A separate PostgreSQL restore matched
every row, verified schema rollback and stopped the isolated server. Production
services were not stopped or used as the restore destination. Seven focused
backup/process/recovery checks passed; the changed-source credential scan found
no private values. The next automatic run is November 4 at 03:00 Asia/Karachi.
No automatic deletion is installed. On November 3 the owner selected local-only
backup storage; no off-machine destination is authorized. GitHub contains source,
not personal data or keys. These backups protect against application problems,
not loss of the PC or its drive. Monitor free disk space; older copies are not
silently removed. At this snapshot size, daily copies consume about 8 GB/month;
the last checked C: free space was approximately 15 GB before restore testing.

For recovery, retain the selected complete .aosvaultbak, host-encryption.key and
runtime-config.bin together with host.json as a path map, but keep the key secret
and outside Git. The configuration contains the record-decryption credentials;
an archive or code clone alone cannot replace it. Preserve any nonempty vault,
attachments and oauth directories in protected storage as well. Do not copy the
live PostgreSQL data directory as a substitute for a consistent backup.

On a replacement Windows host, after installing the documented prerequisites:

1. Clone the private source and run deploy/windows/Setup.ps1.
2. Run verify_recovery.py --postgres-bin <PG-bin> --source <archive>
   --key-file <host-encryption.key> --work <NEW-isolated-check-folder>.
3. Run prepare_database.py with the same source/key/PG-bin and --state pointing
   at a NEW protected runtime directory. Never use the existing live directory.
4. Run configure_host.py --state <new-runtime> --source-config <runtime-config.bin>
   --source-key <host-encryption.key> --archive <archive> --public-url <new-HTTPS-URL>.
   It replaces machine-specific database/endpoint paths and leaves the worker off.
   Recovered Discord configuration enables only the gateway for verification.
5. Restore any separate files and reauthorize providers that require device-bound
   credentials. Establish the new HTTPS Funnel, update the existing private Site's
   backend URL, and install startup through Manage.ps1 -Action InstallStartup.
6. Verify the owner-private channel/gateway, authenticated website/connector,
   backup restoration and retired-service exclusions. Stop the old host before
   enabling one replacement worker. Choose a fresh prospective cutover, never
   replay old queues, then install the local backup task with InstallBackup.

Never upload runtime-config.bin, keys, archives, raw records or logs to GitHub.

Discord checks passed 130 focused cases with isolated PostgreSQL, including the
64-bit snowflake claim regression. Subsequent reply/voice-reference checks passed
(57 passed, 3 PostgreSQL cases skipped in that SQLite run); a Windows activation
environment regression also passed. The original 32-bit JSON order cast rejected
Discord IDs before any send; it now uses BIGINT. Clearing Windows environment
variables broke fresh DNS lookups in the activation helper; it now matches the
supervisor's preserved environment. A known-secret scan checked 537 source files
against 21 locally available private values with no findings. No paid model tests
or synthetic personal production records were used.

Pending: real scheduled delivery, independent phone/laptop
acceptance, device URL updates, full reboot and an off-machine backup copy.
This temporary host requires power, internet, Windows awake/sign-in and Tailscale.

## Archived preparation findings (superseded where noted above)

The following records describe the earlier November 2 preparation stage, not
the current running state.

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
Tailscale is installed from the signature-verified official Windows installer;
this PC still requires owner sign-in. Serve and Funnel are not configured.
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

The portable Python environment installed successfully from the pinned lock.
The dashboard's frozen dependency install failed on registry timeouts; it did
not complete. A Windows PowerShell/Node argument-quoting issue in the setup check
was corrected before this install attempt. Do not treat dependency installation
as application startup or a verified frontend build.

The direct read-only database copy verified TLS using libpq verify-full and the
authenticated provider CA, but stalled before a completeness footer. Its public
endpoint was removed and removal independently verified before stopping the
local exporter. Incomplete encrypted fragments remain outside Git and must never
be used as recovery baselines. Authenticated, bounded-transfer recovery is pending.

Backup batching is now explicitly bounded to 1–32 rows, defaulting to the existing
one-row behavior. The optional batch and metadata-reader checks passed locally:
12 tests passed and one PostgreSQL fixture case skipped. This does not verify a
newer production export or replace the required complete-archive restore check.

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
