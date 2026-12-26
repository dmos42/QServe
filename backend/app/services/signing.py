from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.canonical import canonical_json
from app.config import get_settings


class SigningService:
    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self.private_key = private_key
        self.public_key = private_key.public_key()

    @classmethod
    def from_settings(cls) -> SigningService:
        settings = get_settings()
        raw = settings.signing_key_bytes()
        if raw is None:
            if settings.environment == "production":
                raise RuntimeError("A persistent signing key is required in production")
            return cls(Ed25519PrivateKey.generate())
        key_bytes = raw
        if len(raw) != 32:
            try:
                key_bytes = base64.b64decode(raw, validate=True)
            except ValueError as exc:
                raise RuntimeError("Invalid signing key encoding") from exc
        if len(key_bytes) != 32:
            raise RuntimeError("Ed25519 private key must contain 32 bytes")
        return cls(Ed25519PrivateKey.from_private_bytes(key_bytes))

    def sign_bytes(self, value: bytes) -> str:
        return base64.b64encode(self.private_key.sign(value)).decode()

    def sign_value(self, value: Any) -> str:
        return self.sign_bytes(canonical_json(value))

    def verify_bytes(self, value: bytes, signature: str) -> bool:
        try:
            self.public_key.verify(base64.b64decode(signature, validate=True), value)
            return True
        except (InvalidSignature, ValueError, TypeError):
            return False

    def verify_value(self, value: Any, signature: str) -> bool:
        return self.verify_bytes(canonical_json(value), signature)

    def public_key_base64(self) -> str:
        raw = self.public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def key_id(self) -> str:
        return hashlib.sha256(base64.b64decode(self.public_key_base64())).hexdigest()


@lru_cache
def get_signing_service() -> SigningService:
    return SigningService.from_settings()
