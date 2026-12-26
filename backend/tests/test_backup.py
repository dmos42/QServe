import hashlib
import io
import json
import zipfile

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Asset, BackupRecord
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
        files={"file": ("backup.zip", content, "application/zip")},
        headers=env.headers("admin"),
    )


def test_signed_backup_and_end_of_life_archive(env: Environment) -> None:
    create_running_protocol(env)
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert created.status_code == 201, created.text
    payload = created.json()
    content = download(env, payload["id"])
    assert hashlib.sha256(content).hexdigest() == payload["sha256"]
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert get_signing_service().verify_value(
            manifest, archive.read("manifest.signature").decode()
        )
        assert "database.snapshot" in archive.namelist()
        for name, metadata in manifest["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == metadata["sha256"]
    archive_response = env.client.post("/api/admin/archive", headers=env.headers("admin"))
    assert archive_response.status_code == 201, archive_response.text
    with zipfile.ZipFile(io.BytesIO(download(env, archive_response.json()["id"]))) as archive:
        assert "export/protocols.json" in archive.namelist()
        users = archive.read("export/users.json")
        assert b"password_hash" not in users
        assert "export/auth_sessions.json" not in archive.namelist()
    listing = env.client.get("/api/admin/backups", headers=env.headers("admin"))
    assert listing.status_code == 200
    assert {item["kind"] for item in listing.json()} >= {"backup", "archive"}


def test_restore_rejects_manifest_tampering(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_asset(env, code="EQ-TAMPER")
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    content = download(env, created.json()["id"])
    source = zipfile.ZipFile(io.BytesIO(content))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "manifest.json":
                manifest = json.loads(data)
                manifest["kind"] = "archive"
                data = json.dumps(manifest).encode()
            target.writestr(info, data)
    tampered = output.getvalue()
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    response = restore(env, tampered, hashlib.sha256(tampered).hexdigest())
    assert response.status_code == 422
    env.db.expire_all()
    failed = env.db.scalars(select(BackupRecord).where(BackupRecord.status == "failed")).first()
    assert failed is not None


def test_sqlite_restore_recovers_previous_value(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    asset = create_asset(env, code="EQ-RESTORE")
    created = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert created.status_code == 201, created.text
    content = download(env, created.json()["id"])
    env.db.expire_all()
    stored = env.db.scalar(select(Asset).where(Asset.code == "EQ-RESTORE"))
    assert stored is not None
    stored.name = "Changed after backup"
    env.db.commit()
    env.db.close()
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    response = restore(env, content, created.json()["sha256"])
    assert response.status_code == 201, response.text
    with SessionLocal() as session:
        restored = session.scalar(select(Asset).where(Asset.code == "EQ-RESTORE"))
        assert restored is not None
        assert restored.name == asset["name"]
