"""API keys and webhook signing secrets."""

import hashlib
import secrets

from cryptography.fernet import Fernet

from app.common.config import get_settings


def new_api_key() -> str:
    return f"zk_{secrets.token_urlsafe(32)}"


def hash_api_key(key: str) -> bytes:
    """A plain hash is enough: the key is 256 random bits, so nobody can guess it."""
    return hashlib.sha256(key.encode()).digest()


def new_webhook_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"


def _cipher() -> Fernet:
    key = get_settings().webhook_encryption_key
    if key is None:
        raise RuntimeError("WEBHOOK_ENCRYPTION_KEY is not set")
    return Fernet(key.get_secret_value())


def encrypt(value: str) -> bytes:
    return _cipher().encrypt(value.encode())


def decrypt(value: bytes) -> str:
    return _cipher().decrypt(value).decode()
