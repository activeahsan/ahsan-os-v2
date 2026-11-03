# Ahsan OS v2

Private personal operating system: Python/FastAPI Core, PostgreSQL, background
worker, and an existing React/Vinext dashboard with an owner-private ChatGPT
connector. Core stores canonical records; integrations are projections and
delivery channels. Personal state is deliberately absent from this repository.

## Current status

Project root: F:\Ahsan OS. This checkout is Repository; protected runtime and
historical workspace are under Private. Backups is a link to the protected daily
backup folder. Chat snapshots are under Chats, outside this Git repository.
The former C: project locations are compatibility junctions, not extra hosts.

Core and the recovered PostgreSQL database now run on the Windows desktop.
The existing owner-private hosted dashboard and ChatGPT connector use the new
authenticated HTTPS backend. All 42 recovered tables and 19727 rows passed exact
committed readback. The last recorded event creation in that recovery source is
October 29; this is not evidence that activity continued through the export date.

Discord now replaces Telegram through an owner-and-bot-only #accountability
channel. A real owner /help and reply passed. The desktop worker activated
prospectively on November 3 at 17:08:50 Asia/Karachi; the authenticated connector
reports Discord enabled and future slots scheduled. Scheduled phone push and
voice-note acceptance remain real-use checks. No historical queues were replayed.
See docs/OPERATIONS.md before running anything.

The coaching-loop release adds contextual evidence reads, separately approved
ChatGPT analyses and a competitive, evidence-linked quest board without paid AI
or duplicate XP. Reviews keep immutable numbers and six readable coaching sections.
A dedicated Obsidian notebook is paired at F:\Ahsan OS\Notes. Its first desktop
download passed exact readback for all 293 active documents at cursor 1220;
iPhone download and real owner editing remain separate acceptance checks.

Encrypted local backups run daily at 03:00 Asia/Karachi while signed in. The owner
chose local-only storage: these copies cannot protect against loss of this PC or
its drive. Source code is on GitHub; personal records and recovery keys are not.

## Layout

- Core/: application, migrations, integrations, focused tests and backup tools.
- Dashboard/: existing dashboard and connector source, with its dependency lock.
- deploy/windows/: desktop management and recovery scripts.
- docs/: deployment state and operating instructions, without personal records.

The original Dashboard Git history remains in the original checkout. This
repository starts with a reviewed source snapshot because importing that history
without a complete private-data review could publish retained operational data.

## Recovery requirements

A source clone alone cannot recover personal data. Keep an encrypted database
backup, attachments, required encryption/signing keys and encrypted configuration
in an independently recoverable location outside GitHub. Losing encryption keys
can make otherwise intact backups unreadable.

This temporary host depends on desktop power, internet, Windows uptime and the
chosen remote-access provider. A switched-on PC can still sleep or lose network
connectivity. External reachability must be checked from another network.
