from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from pathlib import Path

import httpx

from .crypto import read_key, unseal
from .obsidian import (
    ensure_vault_structure,
    materialize_event,
    materialize_sensitive_envelope,
    scan_coaching_context,
    scan_marked_notes,
    scan_private_documents,
    write_conflict,
)
from .settings import get_settings


logger = logging.getLogger("ahsan_os.windows_worker")


class WindowsSyncWorker:
    def __init__(self):
        self.settings = get_settings()
        self.base_url = self.settings.core_api_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {self.settings.sync_service_secret}"}
        self.private_key = read_key(self.settings.worker_private_key_path)
        ensure_vault_structure(self.settings.vault_path)

    def sync_once(self) -> dict[str, int]:
        ack_envelopes: list[str] = []
        ack_jobs: list[str] = []
        with httpx.Client(timeout=30.0, headers=self.headers) as client:
            response = client.get(f"{self.base_url}/v1/sync/pull")
            response.raise_for_status()
            batch = response.json()
            for envelope in batch.get("envelopes", []):
                try:
                    ciphertext = base64.b64decode(envelope["ciphertext_b64"])
                    plaintext = unseal(ciphertext, self.private_key)
                    if hashlib.sha256(plaintext).hexdigest() != envelope["checksum"]:
                        raise RuntimeError("envelope checksum mismatch")
                    materialize_sensitive_envelope(self.settings.vault_path, envelope, plaintext)
                    ack_envelopes.append(envelope["envelope_id"])
                except Exception as exc:
                    logger.warning("Envelope materialization failed; item remains unacknowledged: %s", type(exc).__name__)

            for job in batch.get("projection_jobs", []):
                try:
                    job_materialized = True
                    if job["job_type"] == "conflict_note":
                        write_conflict(self.settings.vault_path, job["payload"])
                    elif job["job_type"] == "obsidian_write":
                        # The referenced encrypted envelope is materialized in the
                        # same pull batch; the write job itself carries only the
                        # action identifier and never plaintext.
                        envelope_id = job.get("payload", {}).get("envelope_id")
                        matched = next((item for item in batch.get("envelopes", []) if item["envelope_id"] == envelope_id), None)
                        if matched:
                            ciphertext = base64.b64decode(matched["ciphertext_b64"])
                            plaintext = unseal(ciphertext, self.private_key)
                            if hashlib.sha256(plaintext).hexdigest() != matched["checksum"]:
                                raise RuntimeError("Obsidian write envelope checksum mismatch")
                            materialize_sensitive_envelope(self.settings.vault_path, matched, plaintext)
                        else:
                            job_materialized = False
                    elif job.get("event"):
                        materialize_event(self.settings.vault_path, job["event"])
                    if job_materialized:
                        ack_jobs.append(job["job_id"])
                except Exception as exc:
                    logger.warning("Projection materialization failed; item remains unacknowledged: %s", type(exc).__name__)

            marked = []
            try:
                marked = (
                    scan_marked_notes(self.settings.vault_path)
                    + scan_coaching_context(self.settings.vault_path)
                    + (scan_private_documents(self.settings.vault_path) if self.settings.private_recall_enabled else [])
                )
                if marked:
                    pushed = client.post(
                        f"{self.base_url}/v1/sync/push",
                        json={"worker_id": self.settings.windows_worker_id, "records": marked},
                    )
                    pushed.raise_for_status()
                    for conflict in pushed.json().get("conflicts", []):
                        write_conflict(self.settings.vault_path, conflict)
            except Exception as exc:
                logger.warning("Marked-note upload failed; completed deliveries can still be acknowledged: %s", type(exc).__name__)

            # Heartbeats are best-effort: a temporary heartbeat failure must
            # never discard locally materialized notes or prevent the next
            # sync attempt.  The Core connection status records the last
            # successful worker contact.
            try:
                client.post(
                    f"{self.base_url}/v1/sync/heartbeat",
                    json={"worker_id": self.settings.windows_worker_id, "status": "healthy"},
                ).raise_for_status()
            except Exception:
                logger.warning("Core heartbeat failed")

            if ack_envelopes or ack_jobs:
                acknowledged = client.post(
                    f"{self.base_url}/v1/sync/ack",
                    json={
                        "worker_id": self.settings.windows_worker_id,
                        "envelope_ids": ack_envelopes,
                        "projection_job_ids": ack_jobs,
                    },
                )
                acknowledged.raise_for_status()
        return {"envelopes": len(ack_envelopes), "projections": len(ack_jobs), "marked_records": len(marked)}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    worker = WindowsSyncWorker()
    logger.info("Ahsan OS Windows sync worker started")
    while True:
        try:
            result = worker.sync_once()
            if any(result.values()):
                logger.info("Sync completed: %s", result)
        except Exception:
            logger.error("Windows synchronization failed; retrying without logging private payloads")
        time.sleep(worker.settings.sync_interval_seconds)


if __name__ == "__main__":
    main()
