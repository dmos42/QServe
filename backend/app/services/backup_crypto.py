from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
from pathlib import Path
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.canonical import canonical_json
from app.config import Settings

MAGIC = b"QSRVENC1"
FORMAT = "qserve-encrypted-backup-1"
CHUNK_SIZE = 1024 * 1024
TAG_SIZE = 16
HEADER_LIMIT = 64 * 1024
MAX_CHUNKS = 0xFFFFFFFF


def key_id(key: bytes) -> str:
    return hashlib.sha256(b"QServe backup key id\x00" + key).hexdigest()[:32]


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_encrypted_backup(path: Path) -> bool:
    with path.open("rb") as source:
        return source.read(len(MAGIC)) == MAGIC


def encryption_metadata(header: dict[str, Any]) -> dict[str, Any]:
    return {
        key: header[key]
        for key in (
            "format",
            "key_id",
            "chunk_size",
            "chunks",
            "plain_size",
            "plain_sha256",
        )
    }


def _configured_keys(settings: Settings) -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for key in settings.backup_encryption_keys():
        identifier = key_id(key)
        previous = keys.get(identifier)
        if previous is not None and not hmac.compare_digest(previous, key):
            raise ValueError("Backup encryption key identifier collision")
        keys[identifier] = key
    return keys


def _nonce(base_nonce: bytes, index: int) -> bytes:
    counter = int.from_bytes(base_nonce[8:], "big") ^ index
    return base_nonce[:8] + counter.to_bytes(4, "big")


def _aad(header_bytes: bytes, index: int) -> bytes:
    return struct.pack(">I", len(header_bytes)) + header_bytes + struct.pack(">I", index)


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    content = bytearray()
    while len(content) < size:
        chunk = stream.read(size - len(content))
        if not chunk:
            raise ValueError("Encrypted backup is truncated")
        content.extend(chunk)
    return bytes(content)


def _validate_header(header: Any, header_bytes: bytes, settings: Settings) -> dict[str, Any]:
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise ValueError("Unsupported encrypted backup format")
    if header_bytes != canonical_json(header):
        raise ValueError("Encrypted backup header is not canonical")
    integer_fields = ("chunk_size", "chunks", "plain_size")
    if any(
        not isinstance(header.get(field), int)
        or isinstance(header.get(field), bool)
        for field in integer_fields
    ):
        raise ValueError("Invalid encrypted backup header")
    if header["chunk_size"] != CHUNK_SIZE or not 0 <= header["chunks"] <= MAX_CHUNKS:
        raise ValueError("Invalid encrypted backup chunk layout")
    plain_size = header["plain_size"]
    if plain_size <= 0:
        raise ValueError("Empty encrypted backups are forbidden")
    if plain_size > min(
        settings.max_backup_bytes, settings.max_backup_expanded_bytes
    ):
        raise ValueError("Encrypted backup exceeds safety limits")
    expected_chunks = (plain_size + CHUNK_SIZE - 1) // CHUNK_SIZE
    if header["chunks"] != expected_chunks:
        raise ValueError("Encrypted backup chunk count mismatch")
    identifier = header.get("key_id")
    digest = header.get("plain_sha256")
    if (
        not isinstance(identifier, str)
        or len(identifier) != 32
        or any(character not in "0123456789abcdef" for character in identifier)
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
    ):
        raise ValueError("Invalid encrypted backup identity")
    try:
        nonce = base64.b64decode(header.get("base_nonce", ""), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid encrypted backup nonce") from exc
    if len(nonce) != 12:
        raise ValueError("Invalid encrypted backup nonce")
    return header


def _read_header(
    stream: BinaryIO, settings: Settings
) -> tuple[dict[str, Any], bytes, bytes, bytes]:
    if _read_exact(stream, len(MAGIC)) != MAGIC:
        raise ValueError("Encrypted backup magic is invalid")
    header_size = struct.unpack(">I", _read_exact(stream, 4))[0]
    if not 0 < header_size <= HEADER_LIMIT:
        raise ValueError("Encrypted backup header exceeds safety limits")
    header_bytes = _read_exact(stream, header_size)
    try:
        header = json.loads(header_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid encrypted backup header") from exc
    header = _validate_header(header, header_bytes, settings)
    keys = _configured_keys(settings)
    key = keys.get(header["key_id"])
    if key is None:
        raise ValueError("Backup encryption key is unavailable")
    nonce = base64.b64decode(header["base_nonce"], validate=True)
    return header, header_bytes, key, nonce


def encrypt_backup(source: Path, destination: Path, settings: Settings) -> dict[str, Any]:
    keys = _configured_keys(settings)
    if not keys:
        raise RuntimeError("Backup encryption key is required")
    key = next(iter(keys.values()))
    plain_size = source.stat().st_size
    if plain_size <= 0:
        raise ValueError("Empty backups are forbidden")
    if plain_size > min(
        settings.max_backup_bytes, settings.max_backup_expanded_bytes
    ):
        raise ValueError("Backup exceeds encryption safety limits")
    chunks = (plain_size + CHUNK_SIZE - 1) // CHUNK_SIZE
    if chunks > MAX_CHUNKS:
        raise ValueError("Backup has too many encryption chunks")
    header: dict[str, Any] = {
        "format": FORMAT,
        "key_id": key_id(key),
        "base_nonce": base64.b64encode(os.urandom(12)).decode("ascii"),
        "chunk_size": CHUNK_SIZE,
        "chunks": chunks,
        "plain_size": plain_size,
        "plain_sha256": file_sha256(source),
    }
    header_bytes = canonical_json(header)
    if len(header_bytes) > HEADER_LIMIT:
        raise ValueError("Encrypted backup header is too large")
    nonce = base64.b64decode(header["base_nonce"])
    cipher = AESGCM(key)
    created = False
    try:
        with source.open("rb") as input_stream:
            with destination.open("xb") as output:
                created = True
                output.write(MAGIC)
                output.write(struct.pack(">I", len(header_bytes)))
                output.write(header_bytes)
                for index in range(chunks):
                    plaintext = _read_exact(
                        input_stream,
                        min(CHUNK_SIZE, plain_size - index * CHUNK_SIZE),
                    )
                    encrypted = cipher.encrypt(
                        _nonce(nonce, index), plaintext, _aad(header_bytes, index)
                    )
                    output.write(struct.pack(">I", len(encrypted)))
                    output.write(encrypted)
                if input_stream.read(1):
                    raise ValueError("Backup changed during encryption")
                output.flush()
                os.fsync(output.fileno())
    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise
    return encryption_metadata(header)


def decrypt_backup(source: Path, destination: Path, settings: Settings) -> dict[str, Any]:
    created = False
    try:
        with source.open("rb") as input_stream:
            header, header_bytes, key, nonce = _read_header(input_stream, settings)
            cipher = AESGCM(key)
            digest = hashlib.sha256()
            plain_size = 0
            with destination.open("xb") as output:
                created = True
                for index in range(header["chunks"]):
                    encrypted_size = struct.unpack(">I", _read_exact(input_stream, 4))[0]
                    expected_size = min(
                        CHUNK_SIZE, header["plain_size"] - plain_size
                    ) + TAG_SIZE
                    if encrypted_size != expected_size:
                        raise ValueError("Encrypted backup chunk size mismatch")
                    encrypted = _read_exact(input_stream, encrypted_size)
                    try:
                        plaintext = cipher.decrypt(
                            _nonce(nonce, index),
                            encrypted,
                            _aad(header_bytes, index),
                        )
                    except InvalidTag as exc:
                        raise ValueError(
                            "Backup encryption authentication failed"
                        ) from exc
                    output.write(plaintext)
                    digest.update(plaintext)
                    plain_size += len(plaintext)
                if input_stream.read(1):
                    raise ValueError("Encrypted backup has trailing content")
                if plain_size != header["plain_size"] or not hmac.compare_digest(
                    digest.hexdigest(), header["plain_sha256"]
                ):
                    raise ValueError("Encrypted backup plaintext integrity failure")
                output.flush()
                os.fsync(output.fileno())
    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise
    return header
