from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Any

import pyotp
from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings
from app.models import User


def fernet() -> Fernet:
    settings = get_settings()
    raw: bytes | None = None
    if settings.mfa_encryption_key_file is not None:
        raw = settings.mfa_encryption_key_file.read_bytes().strip()
    elif settings.mfa_encryption_key is not None:
        raw = settings.mfa_encryption_key.get_secret_value().encode()
    elif settings.environment != "production":
        raw = settings.signing_key_bytes()
    if not raw:
        raise RuntimeError("A dedicated MFA encryption key is required")
    digest = hashlib.sha256(b"qserve-mfa-encryption-v1:" + raw).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(secret: str) -> str:
    return fernet().encrypt(secret.encode()).decode()


def decrypt_secret(value: str) -> str:
    try:
        return fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise ValueError("MFA secret cannot be decrypted") from exc


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(user: User, secret: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(
        name=user.username, issuer_name=get_settings().mfa_issuer
    )


def recovery_hash(user: User, code: str) -> str:
    return hashlib.sha256(f"{user.id}:{code}".encode()).hexdigest()


def issue_recovery_codes(user: User, count: int = 8) -> list[str]:
    codes = [secrets.token_urlsafe(12) for _ in range(count)]
    user.mfa_recovery_hashes = [recovery_hash(user, code) for code in codes]
    return codes


def verify_mfa(user: User, code: str | None) -> bool:
    if not code or not user.mfa_secret:
        return False
    candidate = code.strip()
    try:
        secret = decrypt_secret(user.mfa_secret)
        if pyotp.TOTP(secret).verify(candidate, valid_window=1):
            return True
    except ValueError:
        return False
    for stored in list(user.mfa_recovery_hashes or []):
        if secrets.compare_digest(stored, recovery_hash(user, candidate)):
            user.mfa_recovery_hashes = [item for item in user.mfa_recovery_hashes if item != stored]
            return True
    return False


def mfa_required(user: User, reauth_method: str = "password") -> bool:
    return user.mfa_enabled or reauth_method == "password_mfa"


def mfa_state(user: User) -> dict[str, Any]:
    return {
        "enabled": user.mfa_enabled,
        "recovery_codes_remaining": len(user.mfa_recovery_hashes or []),
    }
