from __future__ import annotations

import base64
import hashlib
from functools import lru_cache

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.canonical import canonical_json
from app.config import get_settings


def parse_private_key(raw: bytes | str) -> Ed25519PrivateKey:
    raw_bytes = raw.encode() if isinstance(raw, str) else raw
    key_bytes = raw_bytes
    if len(raw_bytes) != 32:
        try:
            key_bytes = base64.b64decode(raw_bytes, validate=True)
        except ValueError as exc:
            raise RuntimeError("Invalid signing key encoding") from exc
    if len(key_bytes) != 32:
        raise RuntimeError("Ed25519 private key must contain 32 bytes")
    return Ed25519PrivateKey.from_private_bytes(key_bytes)


def public_key_bytes(public_key: Ed25519PublicKey) -> bytes:
    return public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def public_key_base64(public_key: Ed25519PublicKey) -> str:
    return base64.b64encode(public_key_bytes(public_key)).decode()


def public_key_id(public_key: Ed25519PublicKey) -> str:
    return hashlib.sha256(public_key_bytes(public_key)).hexdigest()


class SigningService:
    def __init__(
        self, private_key: Ed25519PrivateKey, previous_keys: tuple[Ed25519PrivateKey, ...] = ()
    ) -> None:
        self.private_key = private_key
        self.public_key = private_key.public_key()
        self.previous_keys = previous_keys

    @classmethod
    def from_settings(cls) -> SigningService:
        settings = get_settings()
        raw = settings.signing_key_bytes()
        if raw is None:
            if settings.environment == "production":
                raise RuntimeError("A persistent signing key is required in production")
            current = Ed25519PrivateKey.generate()
        else:
            current = parse_private_key(raw)
        previous: list[Ed25519PrivateKey] = []
        for value in settings.signing_previous_keys:
            previous.append(parse_private_key(value))
        for path in settings.signing_previous_key_files:
            previous.append(parse_private_key(path.read_bytes().strip()))
        return cls(current, tuple(previous))

    def sign_bytes(self, value: bytes) -> str:
        return base64.b64encode(self.private_key.sign(value)).decode()

    def sign_value(self, value: object) -> str:
        return self.sign_bytes(canonical_json(value))

    def verify_bytes(self, value: bytes, signature: str) -> bool:
        try:
            signature_bytes = base64.b64decode(signature, validate=True)
        except (ValueError, TypeError):
            return False
        for public_key in (self.public_key, *(key.public_key() for key in self.previous_keys)):
            try:
                public_key.verify(signature_bytes, value)
                return True
            except InvalidSignature:
                continue
        return False

    def verify_value(self, value: object, signature: str) -> bool:
        return self.verify_bytes(canonical_json(value), signature)

    def public_key_base64(self) -> str:
        return public_key_base64(self.public_key)

    def key_id(self) -> str:
        return public_key_id(self.public_key)

    def verification_public_keys(self) -> list[dict[str, str]]:
        keys = (self.public_key, *(key.public_key() for key in self.previous_keys))
        return [
            {"algorithm": "Ed25519", "key_id": public_key_id(key), "value": public_key_base64(key)}
            for key in keys
        ]


@lru_cache
def get_signing_service() -> SigningService:
    return SigningService.from_settings()
