# Ahsan OS v2

Private personal operating system: Python/FastAPI Core, PostgreSQL, background
worker, and an existing React/Vinext dashboard with an owner-private ChatGPT
connector. Core stores canonical records; integrations are projections and
delivery channels. Personal state is deliberately absent from this repository.

## Current status

Core and the recovered PostgreSQL database now run on the Windows desktop.
The existing owner-private hosted dashboard and ChatGPT connector use the new
authenticated HTTPS backend. All 42 recovered tables and 19727 rows passed exact
committed readback. The last recorded event creation in that recovery source is
October 29; this is not evidence that activity continued through the export date.

The owner has requested replacing Telegram with Discord. The local worker is
disabled until that channel is connected and verified. No historical queues are
to be replayed. See docs/OPERATIONS.md before running anything.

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
