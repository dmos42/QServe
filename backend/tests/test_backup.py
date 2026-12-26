import hashlib
import io
import json
import tempfile
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Asset, BackupRecord
from app.services import backup as backup_service
from app.services.backup_crypto import decrypt_backup, encrypt_backup
from app.services.signing import get_signing_service
from tests.conftest import Environment, create_asset, create_running_protocol


def download(env: Environment, item_id: str) -> bytes:
    response = env.client.get(f"/api/admin/backups/{item_id}/content", headers=env.headers("admin"))
    assert response.status_code == 200, response.text
    return response.content


def restore(env: Environment, content: bytes, sha256: str):
    return env.client.post(
        "/api/admin/restore",
        data={
            "expected_sha256": sha256,
            "confirmation": "RESTORE",
            "reason": "Qualified disaster recovery test",
        },
        files={"file": ("backup.qserve", content, "application/octet-stream")},
        headers=env.headers("admin"),
    )


def decrypt_content(content: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        encrypted = root / "backup.qserve"
        plaintext = root / "backup.zip"
        encrypted.write_bytes(content)
        decrypt_backup(encrypted, plaintext, get_settings())
        return plaintext.read_bytes()


def encrypt_content(content: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        plaintext = root / "backup.zip"
        encrypted = root / "backup.qserve"
        plaintext.write_bytes(content)
        encrypt_backup(plaintext, encrypted, get_settings())
        return encrypted.read_bytes()


def test_backup_requires_maintenance_and_blocks_other_writes(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "maintenance_mode", False)
    refused = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert refused.status_code == 409
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert created.status_code == 201, created.text
    blocked = env.client.post(
        "/api/sites", json={"code": "BLOCKED", "name": "Blocked"}, headers=env.headers("admin")
    )
    assert blocked.status_code == 503
    readable = env.client.get("/api/sites", headers=env.headers("admin"))
    assert readable.status_code == 200


def test_signed_backup_and_end_of_life_archive(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_running_protocol(env)
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert created.status_code == 201, created.text
    payload = created.json()
    content = download(env, payload["id"])
    assert hashlib.sha256(content).hexdigest() == payload["sha256"]
    assert content.startswith(b"QSRVENC1")
    assert payload["details"]["encryption"]["format"] == "qserve-encrypted-backup-1"
    assert payload["filename"].endswith(".qserve")
    with zipfile.ZipFile(io.BytesIO(decrypt_content(content))) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert get_signing_service().verify_value(
            manifest, archive.read("manifest.signature").decode()
        )
        assert "database.snapshot" in archive.namelist()
        for name, metadata in manifest["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == metadata["sha256"]
    archive_response = env.client.post("/api/admin/archive", headers=env.headers("admin"))
    assert archive_response.status_code == 201, archive_response.text
    archive_content = decrypt_content(download(env, archive_response.json()["id"]))
    with zipfile.ZipFile(io.BytesIO(archive_content)) as archive:
        assert "export/protocols.json" in archive.namelist()
        users = archive.read("export/users.json")
        assert b"password_hash" not in users
        assert b"mfa_secret" not in users
        assert b"mfa_recovery_hashes" not in users
        assert "export/workflow_definitions.json" in archive.namelist()
        assert "export/workflow_tasks.json" in archive.namelist()
        assert "export/auth_sessions.json" not in archive.namelist()
    listing = env.client.get("/api/admin/backups", headers=env.headers("admin"))
    assert listing.status_code == 200
    assert {item["kind"] for item in listing.json()} >= {"backup", "archive"}


def test_restore_rejects_manifest_tampering(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_asset(env, code="EQ-TAMPER")
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    content = download(env, created.json()["id"])
    source = zipfile.ZipFile(io.BytesIO(decrypt_content(content)))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "manifest.json":
                manifest = json.loads(data)
                manifest["kind"] = "archive"
                data = json.dumps(manifest).encode()
            target.writestr(info, data)
    tampered = encrypt_content(output.getvalue())
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    response = restore(env, tampered, hashlib.sha256(tampered).hexdigest())
    assert response.status_code == 422
    env.db.expire_all()
    failed = env.db.scalars(select(BackupRecord).where(BackupRecord.status == "failed")).first()
    assert failed is not None
    assert failed.storage_uri is None
    unavailable = env.client.get(
        f"/api/admin/backups/{failed.id}/content", headers=env.headers("admin")
    )
    assert unavailable.status_code == 409


def test_sqlite_restore_recovers_previous_value(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = create_asset(env, code="EQ-RESTORE")
    settings = get_settings()
    attachments = settings.storage_path / "attachments"
    attachments.mkdir(parents=True, exist_ok=True)
    stored_file = attachments / "evidence.txt"
    stored_file.write_text("before backup", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert created.status_code == 201, created.text
    content = download(env, created.json()["id"])
    env.db.expire_all()
    stored = env.db.scalar(select(Asset).where(Asset.code == "EQ-RESTORE"))
    assert stored is not None
    stored.name = "Changed after backup"
    env.db.commit()
    env.db.close()
    stored_file.write_text("after backup", encoding="utf-8")
    extra = settings.storage_path / "raw-data" / "extra.jsonl"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("new data", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    response = restore(env, content, created.json()["sha256"])
    assert response.status_code == 201, response.text
    with SessionLocal() as session:
        restored = session.scalar(select(Asset).where(Asset.code == "EQ-RESTORE"))
        assert restored is not None
        assert restored.name == asset["name"]
    assert stored_file.read_text(encoding="utf-8") == "before backup"
    assert not extra.exists()


def test_restore_rolls_back_database_and_storage_on_failure(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_asset(env, code="EQ-ROLLBACK")
    settings = get_settings()
    attachments = settings.storage_path / "attachments"
    attachments.mkdir(parents=True, exist_ok=True)
    stored_file = attachments / "evidence.txt"
    stored_file.write_text("before backup", encoding="utf-8")
    monkeypatch.setattr(settings, "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    content = download(env, created.json()["id"])
    stored = env.db.scalar(select(Asset).where(Asset.code == "EQ-ROLLBACK"))
    assert stored is not None
    stored.name = "State before failed restore"
    env.db.commit()
    env.db.close()
    stored_file.write_text("state before failed restore", encoding="utf-8")
    monkeypatch.setattr(settings, "maintenance_mode", True)
    real_restore = backup_service.restore_database
    calls = 0

    def fail_first_restore(settings: object, snapshot: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Simulated restore interruption")
        real_restore(settings, snapshot)

    monkeypatch.setattr(backup_service, "restore_database", fail_first_restore)
    response = restore(env, content, created.json()["sha256"])
    assert response.status_code == 422
    assert calls == 2
    assert stored_file.read_text(encoding="utf-8") == "state before failed restore"
    with SessionLocal() as session:
        asset = session.scalar(select(Asset).where(Asset.code == "EQ-ROLLBACK"))
        assert asset is not None
        assert asset.name == "State before failed restore"
        failed = session.scalars(
            select(BackupRecord).where(BackupRecord.status == "failed")
        ).first()
        assert failed is not None
        assert failed.storage_uri is None
        assert failed.details["error"] == "RuntimeError"
        assert "Simulated restore interruption" not in str(failed.details)


def test_restore_rejects_files_missing_from_signed_manifest(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_asset(env, code="EQ-EXTRA")
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    content = download(env, created.json()["id"])
    source = zipfile.ZipFile(io.BytesIO(decrypt_content(content)))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            target.writestr(info, source.read(info.filename))
        target.writestr("unexpected.txt", "not covered by the manifest")
    tampered = encrypt_content(output.getvalue())
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    response = restore(env, tampered, hashlib.sha256(tampered).hexdigest())
    assert response.status_code == 422


def test_archive_expansion_limit_is_enforced_before_manifest_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "max_backup_expanded_bytes", 1024 * 1024)
    monkeypatch.setattr(settings, "max_backup_expansion_ratio", 1.0)
    monkeypatch.setattr(settings, "allow_legacy_plaintext_restore", True)
    archive = tmp_path / "expanded.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("payload.bin", b"x" * (2 * 1024 * 1024))
    with pytest.raises(ValueError, match="safety limits"):
        backup_service.verify_archive(archive, tmp_path / "content", settings)


def test_verify_archive_bounds_every_compressed_stream_read(
    env: Environment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_asset(env, code="EQ-BOUNDED-READ")
    settings = get_settings()
    monkeypatch.setattr(settings, "maintenance_mode", True)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert created.status_code == 201, created.text
    archive = tmp_path / "backup.zip"
    archive.write_bytes(download(env, created.json()["id"]))
    original_read = zipfile.ZipExtFile.read

    def bounded_read(stream: zipfile.ZipExtFile, size: int = -1) -> bytes:
        assert 0 <= size <= 1024 * 1024, f"Unbounded ZIP read: {size}"
        return original_read(stream, size)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded_read)
    manifest = backup_service.verify_archive(archive, tmp_path / "content", settings)
    assert manifest["format"] == "qserve-backup-1"
