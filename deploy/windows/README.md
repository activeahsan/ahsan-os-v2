# Windows preparation

Prerequisites: Windows, Python 3.13+, Node 22.13+, Git, and PostgreSQL 17+ binaries.
The current restore verifier has been designed for the PostgreSQL application
schema, not copying PostgreSQL data-directory files across major versions.

Run Setup.ps1 from PowerShell to install pinned Python and dashboard dependencies.
It does not activate services. A newer authoritative backup is still required.

verify_recovery.py accepts --postgres-bin, --source, --key-file and --work.
The key file must hold the matching cloud-backup encryption key. Alternatively,
provide --key-bundle with the encrypted recovery bundle and --key-file with its
outer backup key; the inner cloud key is decrypted only in memory. Keep it outside
Git, restrict it to the owner, and preserve the original recovery bundle.
The work directory must be new; it becomes owner/SYSTEM-only. The script starts
an isolated password-protected loopback PostgreSQL cluster, verifies exact typed
row readback, rolls back its temporary schema and stops the cluster in finally.
Private WAL and database files remain in the restricted work directory. They
are not a production installation or a personal-record migration.

Production service registration, automatic startup and remote routing remain
gated on authoritative data recovery and a validated authentication gateway.
