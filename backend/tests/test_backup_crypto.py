import base64
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.config import get_settings
from app.services.backup import verify_archive
from app.services.backup_crypto import (
    CHUNK_SIZE,
    decrypt_backup,
    encrypt_backup,
)


def encoded(value: int) -> str:
    return base64.b64encode(bytes([value]) * 32).decode()


def test_chunked_encryption_rotation_and_tamper_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "backup_encryption_key_file", None)
    monkeypatch.setattr(settings, "backup_encryption_previous_key_files", [])
    monkeypatch.setattr(settings, "backup_encryption_previous_keys", [])
    monkeypatch.setattr(
        settings, "backup_encryption_key", SecretStr(encoded(1))
    )
    source = tmp_path / "source.zip"
    payload = bytes(range(256)) * ((2 * CHUNK_SIZE + 123) // 256 + 1)
    source.write_bytes(payload[: 2 * CHUNK_SIZE + 123])
    first = tmp_path / "first.qserve"
    first_metadata = encrypt_backup(source, first, settings)
    assert first.read_bytes().startswith(b"QSRVENC1")
    assert first_metadata["chunks"] == 3
    assert first_metadata["plain_size"] == len(payload[: 2 * CHUNK_SIZE + 123])

    monkeypatch.setattr(
        settings, "backup_encryption_key", SecretStr(encoded(2))
    )
    monkeypatch.setattr(
        settings,
        "backup_encryption_previous_keys",
        [SecretStr(encoded(1))],
    )
    restored = tmp_path / "restored.zip"
    rotated_metadata = decrypt_backup(first, restored, settings)
    assert rotated_metadata["key_id"] == first_metadata["key_id"]
    assert restored.read_bytes() == source.read_bytes()
    existing = tmp_path / "existing.zip"
    existing.write_bytes(b"preserve me")
    with pytest.raises(FileExistsError):
        decrypt_backup(first, existing, settings)
    assert existing.read_bytes() == b"preserve me"
    second = tmp_path / "second.qserve"
    second_metadata = encrypt_backup(source, second, settings)
    assert second_metadata["key_id"] != first_metadata["key_id"]
    assert second.read_bytes() != first.read_bytes()
    empty = tmp_path / "empty.zip"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match="Empty backups are forbidden"):
        encrypt_backup(empty, tmp_path / "empty.qserve", settings)
    assert not (tmp_path / "empty.qserve").exists()

    tampered = tmp_path / "tampered.qserve"
    content = bytearray(first.read_bytes())
    content[-1] ^= 1
    tampered.write_bytes(content)
    with pytest.raises(ValueError, match="authentication"):
        decrypt_backup(tampered, tmp_path / "tampered.zip", settings)
    assert not (tmp_path / "tampered.zip").exists()


def test_backup_encryption_fails_closed_without_current_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "backup_encryption_key", None)
    monkeypatch.setattr(settings, "backup_encryption_key_file", None)
    monkeypatch.setattr(settings, "backup_encryption_previous_keys", [])
    monkeypatch.setattr(settings, "backup_encryption_previous_key_files", [])
    source = tmp_path / "source.zip"
    source.write_bytes(b"signed backup payload")
    with pytest.raises(RuntimeError, match="key is required"):
        encrypt_backup(source, tmp_path / "backup.qserve", settings)
    assert not (tmp_path / "backup.qserve").exists()


def test_legacy_plaintext_restore_is_explicitly_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "allow_legacy_plaintext_restore", False)
    archive = tmp_path / "legacy.zip"
    archive.write_bytes(b"PK\x03\x04legacy")
    with pytest.raises(ValueError, match="plaintext backups are forbidden"):
        verify_archive(archive, tmp_path / "content", settings)
