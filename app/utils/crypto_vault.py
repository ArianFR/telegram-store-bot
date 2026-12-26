import base64
import hashlib
import logging
from typing import Optional
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings

logger = logging.getLogger("store_bot.crypto_vault")

_ENC_PREFIX = "enc::"
_SALT = b"spotibuy-credential-vault-v1"


def _get_fernet() -> Fernet:
    """Derives a deterministic 32-byte Fernet key from SECRET_KEY via PBKDF2-HMAC-SHA256."""
    if not settings.SECRET_KEY or not str(settings.SECRET_KEY).strip():
        raise ValueError("SECRET_KEY must be configured")
    secret_bytes = str(settings.SECRET_KEY).encode("utf-8")
    derived = hashlib.pbkdf2_hmac("sha256", secret_bytes, _SALT, 100_000, dklen=32)
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_secret(plaintext: Optional[str]) -> Optional[str]:
    """Encrypts a sensitive credential or VPN config string at rest (idempotent)."""
    if plaintext is None:
        return None
    clean = str(plaintext).strip()
    if not clean:
        return None
    if clean.startswith(_ENC_PREFIX):
        return clean
    token = _get_fernet().encrypt(clean.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def decrypt_secret(ciphertext: Optional[str]) -> str:
    """Decrypts an encrypted credential string; safely handles legacy or empty values."""
    if not ciphertext:
        return ""
    raw = str(ciphertext).strip()
    if not raw:
        return ""
    if not raw.startswith(_ENC_PREFIX):
        return raw
    token = raw[len(_ENC_PREFIX) :]
    try:
        return _get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, Exception) as exc:
        logger.warning(
            f"Failed to decrypt vault field (SECRET_KEY mismatch or corrupt token): {type(exc).__name__}"
        )
        return ""


def mask_secret(secret_val: Optional[str]) -> str:
    """Masks a secret value for safe non-privileged rendering."""
    plain = (
        decrypt_secret(secret_val)
        if (secret_val and str(secret_val).startswith(_ENC_PREFIX))
        else (secret_val or "")
    )
    if not plain:
        return "—"
    if len(plain) <= 4:
        return "••••••••"
    return f"{plain[:2]}••••••{plain[-2:]}"
