from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from datetime import date, datetime
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.audit import record_audit, verify_audit_chain
from app.canonical import canonical_json
from app.config import Settings, get_settings
from app.db import Base, engine
from app.dependencies import AuthContext
from app.models import BackupRecord, utcnow
from app.services.signing import get_signing_service

STORAGE_DIRECTORIES = ("attachments", "imports", "reports", "raw-data")
EXPORT_TABLES = (
    "users",
    "roles",
    "user_roles",
    "sites",
    "assets",
    "document_templates",
    "protocols",
    "protocol_results",
    "attachments",
    "raw_data_sets",
    "deviations",
    "audit_events",
    "audit_chain",
    "signatures",
    "offline_grants",
    "offline_packages",
    "sync_batches",
    "sync_events",
    "device_chains",
    "reports",
    "import_batches",
    "notifications",
)
SENSITIVE_COLUMNS = {"password_hash", "access_token_hash", "refresh_token_hash"}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup_payload(item: BackupRecord) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "kind": item.kind,
        "filename": item.filename,
        "sha256": item.sha256,
        "size_bytes": item.size_bytes,
        "status": item.status,
        "details": item.details,
        "created_by": str(item.created_by),
        "created_at": item.created_at.isoformat(),
    }


def json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (UUID, datetime, date)):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode()}
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return str(value)


def database_snapshot(settings: Settings, destination: Path) -> None:
    url = make_url(settings.database_url)
    if url.drivername.startswith("sqlite"):
        if not url.database or url.database == ":memory:":
            raise RuntimeError("SQLite backup requires a file database")
        source = sqlite3.connect(f"file:{Path(url.database).absolute()}?mode=ro", uri=True)
        target = sqlite3.connect(destination)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        return
    if url.drivername.startswith("postgresql"):
        command = [
            "pg_dump",
            "--format=custom",
            "--file",
            str(destination),
            "--host",
            url.host or "localhost",
            "--port",
            str(url.port or 5432),
            "--username",
            url.username or "postgres",
            "--dbname",
            url.database or "postgres",
        ]
        environment = os.environ.copy()
        if url.password:
            environment["PGPASSWORD"] = url.password
        try:
            subprocess.run(command, check=True, capture_output=True, env=environment)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise RuntimeError("PostgreSQL backup failed") from exc
        return
    raise RuntimeError("Unsupported database dialect")


def restore_database(settings: Settings, snapshot: Path) -> None:
    url = make_url(settings.database_url)
    if url.drivername.startswith("sqlite"):
        if not url.database or url.database == ":memory:":
            raise RuntimeError("SQLite restore requires a file database")
        connection = sqlite3.connect(snapshot)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise RuntimeError("SQLite integrity check failed")
        finally:
            connection.close()
        target = Path(url.database).absolute()
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.restore")
        engine.dispose()
        try:
            shutil.copy2(snapshot, temporary)
            with temporary.open("rb+") as source:
                source.flush()
                os.fsync(source.fileno())
            os.replace(temporary, target)
        finally:
            engine.dispose()
            if temporary.exists():
                temporary.unlink()
        return
    if url.drivername.startswith("postgresql"):
        command = [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--exit-on-error",
            "--host",
            url.host or "localhost",
            "--port",
            str(url.port or 5432),
            "--username",
            url.username or "postgres",
            "--dbname",
            url.database or "postgres",
            str(snapshot),
        ]
        environment = os.environ.copy()
        if url.password:
            environment["PGPASSWORD"] = url.password
        try:
            subprocess.run(command, check=True, capture_output=True, env=environment)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise RuntimeError("PostgreSQL restore failed") from exc
        return
    raise RuntimeError("Unsupported database dialect")


def export_snapshots(db: Session, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for table_name in EXPORT_TABLES:
        table = Base.metadata.tables.get(table_name)
        if table is None:
            continue
        rows = db.execute(select(table)).mappings().all()
        sanitized = [
            {key: json_value(value) for key, value in row.items() if key not in SENSITIVE_COLUMNS}
            for row in rows
        ]
        (destination / f"{table_name}.json").write_bytes(canonical_json(sanitized))


def create_backup(db: Session, context: AuthContext, kind: str = "backup") -> BackupRecord:
    if kind not in {"backup", "archive"}:
        raise ValueError("Unsupported backup kind")
    settings = get_settings()
    valid, event_count = verify_audit_chain(db)
    if not valid:
        raise RuntimeError("Audit chain verification failed; backup refused")
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    (settings.storage_path / "tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="qserve-backup-", dir=settings.storage_path / "tmp"
    ) as temporary_name:
        temporary = Path(temporary_name)
        snapshot = temporary / "database.snapshot"
        database_snapshot(settings, snapshot)
        storage_root = temporary / "storage"
        storage_state: dict[str, bool] = {}
        for name in STORAGE_DIRECTORIES:
            source = settings.storage_path / name
            storage_state[name] = source.exists()
            if source.exists():
                shutil.copytree(source, storage_root / name)
        if kind == "archive":
            export_snapshots(db, temporary / "export")
        files: dict[str, Any] = {}
        for path in sorted(temporary.rglob("*")):
            if path.is_file():
                relative = path.relative_to(temporary).as_posix()
                files[relative] = {"sha256": file_sha256(path), "size_bytes": path.stat().st_size}
        manifest = {
            "format": "qserve-backup-1",
            "kind": kind,
            "created_at": utcnow().isoformat(),
            "database_file": "database.snapshot",
            "storage": storage_state,
            "audit": {"valid": valid, "events": event_count},
            "files": files,
        }
        manifest_bytes = canonical_json(manifest)
        (temporary / "manifest.json").write_bytes(manifest_bytes)
        signature = get_signing_service().sign_value(manifest)
        (temporary / "manifest.signature").write_text(signature, encoding="ascii")
        archive = temporary / "qserve.zip"
        with zipfile.ZipFile(
            archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as output:
            for path in sorted(temporary.rglob("*")):
                if path.is_file() and path != archive:
                    output.write(path, path.relative_to(temporary).as_posix())
        sha256 = file_sha256(archive)
        destination = settings.storage_path / "backups" / sha256[:2] / f"{sha256}.zip"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if file_sha256(destination) != sha256:
                raise RuntimeError("Existing backup integrity failure")
        else:
            os.replace(archive, destination)
        item = BackupRecord(
            kind=kind,
            filename=f"qserve-{kind}-{utcnow().strftime('%Y%m%dT%H%M%SZ')}.zip",
            sha256=sha256,
            storage_uri=str(destination),
            size_bytes=destination.stat().st_size,
            status="completed",
            details={
                "manifest": manifest,
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            },
            created_by=context.user.id,
        )
        db.add(item)
        db.flush()
        record_audit(
            db,
            f"{kind}.created",
            "backup",
            item.id,
            context.user.id,
            new_value=backup_payload(item),
            request_id=context.request_id,
        )
        db.commit()
        return item


def safe_archive_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name:
        raise ValueError("Unsafe archive path")
    return path


def verify_archive(archive: Path, destination: Path, settings: Settings) -> dict[str, Any]:
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as source:
        infos = source.infolist()
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise ValueError("Duplicate archive entries")
        if (
            len(infos) > 100_000
            or sum(info.file_size for info in infos) > settings.max_backup_bytes * 10
        ):
            raise ValueError("Archive exceeds safety limits")
        for info in infos:
            safe_archive_name(info.filename)
            if info.external_attr >> 16 & 0o170000 == 0o120000:
                raise ValueError("Archive links are forbidden")
        try:
            manifest = json.loads(source.read("manifest.json"))
            signature = source.read("manifest.signature").decode("ascii")
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid backup manifest") from exc
        if not isinstance(manifest, dict) or manifest.get("format") != "qserve-backup-1":
            raise ValueError("Unsupported backup format")
        if not get_signing_service().verify_value(manifest, signature):
            raise ValueError("Backup manifest signature is invalid")
        files = manifest.get("files")
        if not isinstance(files, dict):
            raise ValueError("Invalid backup file manifest")
        for name, metadata in files.items():
            safe_archive_name(name)
            if (
                not isinstance(metadata, dict)
                or not isinstance(metadata.get("sha256"), str)
                or not isinstance(metadata.get("size_bytes"), int)
            ):
                raise ValueError("Invalid file manifest entry")
            info = source.getinfo(name)
            if info.file_size != metadata["size_bytes"]:
                raise ValueError("Backup file size mismatch")
            digest = hashlib.sha256()
            with source.open(info) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != metadata["sha256"]:
                raise ValueError("Backup file hash mismatch")
        for info in infos:
            target = destination.joinpath(*safe_archive_name(info.filename).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(info) as stream, target.open("xb") as output:
                shutil.copyfileobj(stream, output)
    return manifest


def restore_storage(settings: Settings, content: Path, manifest: dict[str, Any]) -> None:
    state = manifest.get("storage", {})
    if not isinstance(state, dict):
        raise ValueError("Invalid storage manifest")
    for name in STORAGE_DIRECTORIES:
        if not isinstance(state.get(name), bool):
            raise ValueError("Invalid storage state")
        source = content / "storage" / name
        target = settings.storage_path / name
        if state[name] and not source.is_dir():
            raise ValueError("Storage directory is missing")
        if target.exists():
            shutil.rmtree(target)
        if state[name]:
            shutil.copytree(source, target)


def restore_backup(
    db: Session, context: AuthContext, archive: Path, sha256: str, reason: str
) -> BackupRecord:
    settings = get_settings()
    (settings.storage_path / "tmp").mkdir(parents=True, exist_ok=True)
    if not settings.maintenance_mode:
        raise RuntimeError("Maintenance mode is required")
    if len(reason.strip()) < 10:
        raise ValueError("Restore reason must contain at least 10 characters")
    if file_sha256(archive) != sha256:
        raise ValueError("Archive hash does not match expected value")
    with tempfile.TemporaryDirectory(
        prefix="qserve-restore-", dir=settings.storage_path / "tmp"
    ) as temporary_name:
        content = Path(temporary_name) / "content"
        manifest = verify_archive(archive, content, settings)
        snapshot = content / str(manifest.get("database_file", ""))
        if not snapshot.is_file():
            raise ValueError("Database snapshot is missing")
        db.rollback()
        restore_database(settings, snapshot)
        restore_storage(settings, content, manifest)
    item = BackupRecord(
        kind="restore",
        filename=archive.name,
        sha256=sha256,
        storage_uri=str(archive),
        size_bytes=archive.stat().st_size,
        status="completed",
        details={"reason": reason, "manifest": manifest},
        created_by=context.user.id,
    )
    db.add(item)
    db.flush()
    record_audit(
        db,
        "restore.completed",
        "backup",
        item.id,
        context.user.id,
        new_value=backup_payload(item),
        reason=reason,
        request_id=context.request_id,
    )
    db.commit()
    return item
