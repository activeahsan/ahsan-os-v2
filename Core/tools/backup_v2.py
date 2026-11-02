from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from nacl.secret import SecretBox


MAGIC = b"AHSANOS2\x00"
CORE_ROOT = Path(__file__).resolve().parents[1]
AHSAN_ROOT = CORE_ROOT.parent
DEFAULT_VAULT = AHSAN_ROOT / "Vault"
DEFAULT_DASHBOARD = AHSAN_ROOT / "Dashboard"
DEFAULT_BACKUP_ROOT = AHSAN_ROOT / "Backups" / "v2-encrypted"
DEFAULT_KEY = CORE_ROOT / "data" / "keys" / "backup_encryption.key"

CORE_ITEMS = (
    "ahsan_os", "alembic", "docs", "history", "integrations", "tools", "tests", "alembic.ini",
    "Dockerfile", "Procfile", "pyproject.toml", "railway.toml",
    "requirements.txt", ".env.example",
)
DASHBOARD_ITEMS = (
    "app", "components", "db", "lib", "public", "scripts", ".openai", "package.json",
    "pnpm-lock.yaml", "pnpm-workspace.yaml", "cloudflare-env.d.ts", "components.json",
    "drizzle.config.ts", "eslint.config.mjs", "next.config.ts", "postcss.config.mjs",
    "tsconfig.json", "vite.config.ts",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def add_path(archive: zipfile.ZipFile, source: Path, destination: str, manifest: list[dict[str, object]]) -> None:
    if not source.exists():
        return
    files = [source] if source.is_file() else [item for item in source.rglob("*") if item.is_file()]
    for item in files:
        arcname = destination if source.is_file() else f"{destination}/{item.relative_to(source).as_posix()}"
        archive.write(item, arcname)
        manifest.append({"path": arcname, "bytes": item.stat().st_size, "sha256": sha256(item)})


def backup_database(staging: Path, database_url: str) -> Path:
    if database_url.startswith("sqlite"):
        raw = database_url.split("///", 1)[-1]
        source = Path(raw)
        if not source.is_absolute():
            source = CORE_ROOT / source
        if not source.exists():
            raise FileNotFoundError(f"SQLite database not found: {source}")
        destination = staging / "database.sqlite3"
        with closing(sqlite3.connect(source)) as source_db, closing(sqlite3.connect(destination)) as target_db:
            source_db.backup(target_db)
        return destination

    if database_url.startswith(("postgresql://", "postgres://", "postgresql+psycopg://")):
        executable = shutil.which("pg_dump")
        if not executable:
            raise RuntimeError("pg_dump is required for PostgreSQL backups")
        output = staging / "database.dump"
        pg_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        subprocess.run(
            [executable, "--format=custom", "--no-owner", "--file", str(output), pg_url],
            check=True,
            env={**os.environ, "PGAPPNAME": "ahsan-os-backup"},
        )
        return output
    raise ValueError("Unsupported DATABASE_URL")


def read_key(path: Path) -> bytes:
    key = base64.urlsafe_b64decode(path.read_text(encoding="ascii").strip().encode("ascii"))
    if len(key) != SecretBox.KEY_SIZE:
        raise ValueError("Backup encryption key has the wrong length")
    return key


def encrypt_archive(zip_path: Path, target: Path, key_path: Path) -> None:
    target.write_bytes(MAGIC + bytes(SecretBox(read_key(key_path)).encrypt(zip_path.read_bytes())))


def validate_backup_root(path: Path) -> Path:
    resolved = path.resolve()
    if resolved in {Path(resolved.anchor), AHSAN_ROOT.resolve(), CORE_ROOT.resolve()}:
        raise ValueError("Backup root must be a dedicated subdirectory")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def prune(tier_dir: Path, keep: int) -> None:
    archives = sorted(tier_dir.glob("*.aosbak"), key=lambda item: item.stat().st_mtime, reverse=True)
    for expired in archives[keep:]:
        expired.unlink()


def choose_tiers(now: datetime, requested: str) -> list[str]:
    if requested != "auto":
        return [requested]
    tiers = ["daily"]
    if now.weekday() == 6:
        tiers.append("weekly")
    if now.day == 1:
        tiers.append("monthly")
    return tiers


def mirror_backup(path: Path, tier: str, core_url: str, secret: str) -> dict[str, object]:
    response = httpx.post(
        f"{core_url.rstrip('/')}/v1/backups/upload",
        content=path.read_bytes(),
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/octet-stream",
            "X-Backup-Filename": path.name,
            "X-Backup-Tier": tier,
            "X-Backup-Sha256": sha256(path),
        },
        timeout=120,
    )
    response.raise_for_status()
    result = response.json()
    return {
        "status": str(result.get("status", "uploaded")),
        "filename": path.name,
    }


def main() -> None:
    load_dotenv(CORE_ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description="Create an encrypted Ahsan OS V2 backup")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", "sqlite:///data/ahsan_os_v2.sqlite3"))
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    parser.add_argument("--dashboard", type=Path, default=DEFAULT_DASHBOARD)
    parser.add_argument("--backup-root", type=Path, default=DEFAULT_BACKUP_ROOT)
    parser.add_argument("--key", type=Path, default=Path(os.getenv("BACKUP_ENCRYPTION_KEY_FILE", DEFAULT_KEY)))
    parser.add_argument("--tier", choices=("auto", "daily", "weekly", "monthly"), default="auto")
    parser.add_argument("--no-cloud-mirror", action="store_true")
    args = parser.parse_args()

    if not args.key.is_file():
        raise FileNotFoundError("Backup encryption key is missing. Run tools/generate_v2_keys.py and store an offline copy.")
    root = validate_backup_root(args.backup_root)
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")

    with tempfile.TemporaryDirectory(prefix="ahsan-os-backup-") as temporary:
        staging = Path(temporary)
        database = backup_database(staging, args.database_url)
        zip_path = staging / "snapshot.zip"
        manifest: list[dict[str, object]] = []
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            add_path(archive, database, f"database/{database.name}", manifest)
            for item in CORE_ITEMS:
                add_path(archive, CORE_ROOT / item, f"core/{item}", manifest)
            add_path(archive, args.vault, "vault", manifest)
            for item in DASHBOARD_ITEMS:
                add_path(archive, args.dashboard / item, f"dashboard/{item}", manifest)
            archive.writestr("manifest.json", json.dumps({
                "format": "ahsan-os-v2-backup",
                "created_at_utc": now.isoformat(),
                "database_kind": urlsplit(args.database_url.replace("postgresql+psycopg", "postgresql")).scheme,
                "files": manifest,
                "secrets_excluded": True,
            }, indent=2, sort_keys=True))

        outputs = []
        for tier in choose_tiers(now, args.tier):
            tier_dir = root / tier
            tier_dir.mkdir(parents=True, exist_ok=True)
            target = tier_dir / f"ahsan-os-v2-{tier}-{stamp}.aosbak"
            encrypt_archive(zip_path, target, args.key)
            outputs.append(target)
        for tier, keep in (("daily", 7), ("weekly", 4), ("monthly", 6)):
            directory = root / tier
            if directory.exists():
                prune(directory, keep)

    mirror_results: list[dict[str, object]] = []
    core_url = os.getenv("CORE_API_URL", "")
    sync_secret = os.getenv("SYNC_SERVICE_SECRET", "")
    if not args.no_cloud_mirror and core_url and sync_secret:
        for path in outputs:
            tier = path.parent.name
            try:
                mirror_results.append(mirror_backup(path, tier, core_url, sync_secret))
            except Exception as exc:
                mirror_results.append({
                    "status": "error",
                    "filename": path.name,
                    "error": type(exc).__name__,
                })
    else:
        mirror_results.append({"status": "skipped", "reason": "not_configured"})

    print(json.dumps({
        "created": [str(path) for path in outputs],
        "encrypted": True,
        "secrets_excluded": True,
        "cloud_mirror": mirror_results,
    }))


if __name__ == "__main__":
    main()
