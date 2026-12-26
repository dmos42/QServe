import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def hash_value(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


def chain_hash(previous_hash: str, value: Any) -> str:
    return sha256_bytes(bytes.fromhex(previous_hash) + canonical_json(value))
