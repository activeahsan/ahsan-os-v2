from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

try:
    from tools.backup_v2 import DEFAULT_KEY, MAGIC, read_key
except ModuleNotFoundError:  # Support direct execution: python tools/restore_v2.py
    from backup_v2 import DEFAULT_KEY, MAGIC, read_key


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_member(name: str) -> bool:
    path = Path(name)
    return not path.is_absolute() and ".." not in path.parts


def main() -> None:
    parser = argparse.ArgumentParser(description="Restore and verify an encrypted Ahsan OS V2 backup")
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY)
    args = parser.parse_args()

    output = args.output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Restore output must be a new or empty directory")
    output.mkdir(parents=True, exist_ok=True)

    raw = args.archive.read_bytes()
    if not raw.startswith(MAGIC):
        raise ValueError("Not an Ahsan OS V2 encrypted backup")
    try:
        plaintext = SecretBox(read_key(args.key)).decrypt(raw[len(MAGIC):])
    except CryptoError as exc:
        raise ValueError("Backup authentication failed; wrong key or damaged archive") from exc

    zip_path = output / ".restore.zip"
    zip_path.write_bytes(plaintext)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            if any(not safe_member(item.filename) for item in archive.infolist()):
                raise ValueError("Backup contains an unsafe path")
            archive.extractall(output)
    finally:
        zip_path.unlink(missing_ok=True)

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    failures = []
    for entry in manifest["files"]:
        restored = output / entry["path"]
        if not restored.is_file() or restored.stat().st_size != entry["bytes"] or sha256(restored) != entry["sha256"]:
            failures.append(entry["path"])
    if failures:
        raise ValueError(f"Restore verification failed for {len(failures)} files")
    print(json.dumps({"verified": True, "files": len(manifest["files"]), "output": str(output)}))


if __name__ == "__main__":
    main()
