import hashlib
import json
import math
import re
from typing import Any

MAX_SAFE_INTEGER = 2**53 - 1
_SCIENTIFIC = re.compile(r"^(-?)(\d+)(?:\.(\d+))?[eE]([+-]?\d+)$")


def _fixed_17(value: float) -> str:
    text = format(value, ".17g")
    match = _SCIENTIFIC.fullmatch(text)
    if match is None:
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    sign, integer, fraction, exponent_text = match.groups()
    digits = integer + (fraction or "")
    position = 1 + int(exponent_text)
    if position <= 0:
        result = "0." + "0" * (-position) + digits
    elif position >= len(digits):
        result = digits + "0" * (position - len(digits))
    else:
        result = digits[:position] + "." + digits[position:]
    if "." in result:
        result = result.rstrip("0").rstrip(".")
    return sign + result


def _number(value: int | float) -> str:
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise ValueError("Integer exceeds the cross-language safe range")
        return str(value)
    if not math.isfinite(value):
        raise ValueError("Non-finite numbers cannot be canonicalized")
    if value == 0:
        return "0"
    if value.is_integer() and abs(value) <= MAX_SAFE_INTEGER:
        return str(int(value))
    return _fixed_17(value)


def _serialize(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_serialize(item) for item in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Canonical object keys must be strings")
        return (
            "{"
            + ",".join(
                json.dumps(key, ensure_ascii=False) + ":" + _serialize(value[key])
                for key in sorted(value)
            )
            + "}"
        )
    raise ValueError("Unsupported canonical value")


def canonical_json(value: Any) -> bytes:
    return _serialize(value).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def hash_value(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


def chain_hash(previous_hash: str, value: Any) -> str:
    return sha256_bytes(bytes.fromhex(previous_hash) + canonical_json(value))
