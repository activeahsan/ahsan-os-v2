from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from nacl.public import PrivateKey, PublicKey, SealedBox
from nacl.secret import SecretBox
from nacl.utils import random as random_bytes


def _decode_key(value: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(value.encode("ascii"))
    except Exception as exc:
        raise ValueError("invalid base64 encryption key") from exc


def read_key(path: Path) -> str:
    return path.read_text(encoding="ascii").strip()


def generate_keypair() -> tuple[str, str]:
    private = PrivateKey.generate()
    public = private.public_key
    return (
        base64.urlsafe_b64encode(bytes(private)).decode("ascii"),
        base64.urlsafe_b64encode(bytes(public)).decode("ascii"),
    )


def seal(plaintext: bytes, public_key_b64: str) -> tuple[bytes, str]:
    ciphertext = SealedBox(PublicKey(_decode_key(public_key_b64))).encrypt(plaintext)
    return ciphertext, hashlib.sha256(plaintext).hexdigest()


def unseal(ciphertext: bytes, private_key_b64: str) -> bytes:
    return SealedBox(PrivateKey(_decode_key(private_key_b64))).decrypt(ciphertext)


def encrypt_secret(plaintext: bytes, symmetric_key_b64: str) -> bytes:
    return bytes(SecretBox(_decode_key(symmetric_key_b64)).encrypt(plaintext))


def decrypt_secret(ciphertext: bytes, symmetric_key_b64: str) -> bytes:
    return SecretBox(_decode_key(symmetric_key_b64)).decrypt(ciphertext)


def generate_symmetric_key() -> str:
    return base64.urlsafe_b64encode(random_bytes(SecretBox.KEY_SIZE)).decode("ascii")
