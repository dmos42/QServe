from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import BackupRecord
from app.services.backup import backup_payload, file_sha256, restore_backup
from app.services.backup import create_backup as build_backup
from app.services.rate_limit import authenticated_rate_limit

router = APIRouter(prefix="/api/admin", tags=["backup"])


def require_maintenance() -> None:
    if not get_settings().maintenance_mode:
        raise HTTPException(status_code=409, detail="Maintenance mode is required")


@router.post("/backups", status_code=201)
def create_backup_route(
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    authorize(context, "backup.admin")
    require_maintenance()
    return backup_payload(build_backup(db, context, "backup"))


@router.post("/archive", status_code=201)
def create_archive_route(
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    authorize(context, "archive.admin")
    require_maintenance()
    return backup_payload(build_backup(db, context, "archive"))


@router.get("/backups")
def list_backups(
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    authorize(context, "backup.read")
    items = db.scalars(
        select(BackupRecord).order_by(BackupRecord.created_at.desc()).limit(100)
    ).all()
    return [backup_payload(item) for item in items]


@router.get("/backups/{item_id}/content")
def download_backup(
    item_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> FileResponse:
    authorize(context, "backup.read")
    item = db.get(BackupRecord, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Backup not found")
    if item.status != "completed" or item.storage_uri is None:
        raise HTTPException(status_code=409, detail="Backup content is not available")
    path = Path(item.storage_uri)
    if not path.is_file() or file_sha256(path) != item.sha256:
        raise HTTPException(status_code=409, detail="Backup integrity failure")
    record_audit(
        db, "backup.consulted", "backup", item.id, context.user.id, request_id=context.request_id
    )
    db.commit()
    media_type = (
        "application/octet-stream"
        if item.filename.endswith(".qserve")
        else "application/zip"
    )
    return FileResponse(path, media_type=media_type, filename=item.filename)


@router.post("/restore", status_code=201)
async def restore_backup_route(
    file: UploadFile = File(...),
    expected_sha256: str = Form(..., pattern="^[0-9a-f]{64}$"),
    confirmation: str = Form(...),
    reason: str = Form(..., min_length=10, max_length=2000),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    authorize(context, "backup.restore")
    settings = get_settings()
    require_maintenance()
    if confirmation != "RESTORE":
        raise HTTPException(status_code=422, detail="Restore confirmation does not match")
    temporary = settings.storage_path / "tmp" / f"{uuid4().hex}.restore-upload"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    try:
        with temporary.open("xb") as target:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_backup_bytes:
                    raise HTTPException(status_code=413, detail="Backup too large")
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        actual_sha256 = digest.hexdigest()
        if actual_sha256 != expected_sha256:
            raise HTTPException(
                status_code=422, detail="Archive hash does not match expected value"
            )
        try:
            item = restore_backup(db, context, temporary, actual_sha256, reason)
            return backup_payload(item)
        except (ValueError, RuntimeError, OSError) as exc:
            db.rollback()
            failed = BackupRecord(
                kind="restore",
                filename=file.filename or "restore.zip",
                sha256=actual_sha256,
                storage_uri=None,
                size_bytes=size,
                status="failed",
                details={"reason": reason, "error": type(exc).__name__},
                created_by=context.user.id,
            )
            db.add(failed)
            db.flush()
            record_audit(
                db,
                "restore.failed",
                "backup",
                failed.id,
                context.user.id,
                new_value=backup_payload(failed),
                reason=reason,
                request_id=context.request_id,
            )
            db.commit()
            raise HTTPException(
                status_code=422, detail="Restore verification or execution failed"
            ) from exc
    finally:
        await file.close()
        if temporary.exists():
            temporary.unlink()
