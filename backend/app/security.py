import hashlib
import secrets
from datetime import UTC, datetime

from pwdlib import PasswordHash

from app.models import User

password_hasher = PasswordHash.recommended()


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def hash_password(password: str) -> str:
    if len(password) < 12 or len(password) > 128:
        raise ValueError("Password must contain between 12 and 128 characters")
    return password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password, password_hash)
    except (TypeError, ValueError):
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def user_can_authenticate(user: User, at: datetime | None = None) -> bool:
    current = at or utcnow()
    if not user.active:
        return False
    if user.expires_at is not None and as_utc(user.expires_at) <= current:
        return False
    if user.locked_until is not None and as_utc(user.locked_until) > current:
        return False
    return True
