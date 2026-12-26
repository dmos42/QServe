import hashlib
import os
import re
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
from app.models import Attachment, Deviation, ProtocolResult
from app.routers.common import get_protocol

router = APIRouter(prefix="/api/attachments", tags=["attachments"])
ALLOWED_MEDIA_TYPES = {
    "image/jpeg",
    "image/png",
    "application/pdf",
    "text/csv",
    "text/plain",
    "application/json",
    "application/xml",
    "text/xml",
    "application/octet-stream",
}


def safe_filename(value: str) -> str:
    name = Path(value).name.replace("\\", "_").replace("\r", "_").replace("\n", "_")
    return re.sub(r"[^a-zA-Z0-9._ -]", "_", name)[:255] or "attachment.bin"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def attachment_payload(item: Attachment) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "protocol_id": str(item.protocol_id) if item.protocol_id else None,
        "result_id": str(item.result_id) if item.result_id else None,
        "deviation_id": str(item.deviation_id) if item.deviation_id else None,
        "original_name": item.original_name,
        "media_type": item.media_type,
        "size_bytes": item.size_bytes,
        "sha256": item.sha256,
        "created_by": str(item.created_by),
        "created_at": item.created_at.isoformat(),
        "deleted_at": item.deleted_at.isoformat() if item.deleted_at else None,
    }


@router.post("", status_code=201)
async def upload_attachment(
    protocol_id: UUID = Form(...),
    file: UploadFile = File(...),
    result_id: UUID | None = Form(default=None),
    deviation_id: UUID | None = Form(default=None),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "attachment.create", protocol.site_id, protocol.domain)
    if result_id is not None:
        result = db.get(ProtocolResult, result_id)
        if result is None or result.protocol_id != protocol.id:
            raise HTTPException(status_code=422, detail="Invalid result attachment link")
    if deviation_id is not None:
        deviation = db.get(Deviation, deviation_id)
        if deviation is None or deviation.protocol_id != protocol.id:
            raise HTTPException(status_code=422, detail="Invalid deviation attachment link")
    settings = get_settings()
    media_type = (file.content_type or "application/octet-stream").lower()
    if media_type not in ALLOWED_MEDIA_TYPES:
        raise HTTPException(status_code=415, detail="Unsupported media type")
    original_name = safe_filename(file.filename or "attachment.bin")
    temporary = settings.storage_path / "tmp" / f"{uuid4().hex}.upload"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    try:
        with temporary.open("xb") as target:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(status_code=413, detail="File too large")
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
        sha256 = digest.hexdigest()
        destination = settings.storage_path / "attachments" / sha256[:2] / f"{sha256}.bin"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if file_sha256(destination) != sha256:
                raise HTTPException(status_code=409, detail="Existing attachment integrity failure")
            temporary.unlink()
        else:
            os.replace(temporary, destination)
        item = Attachment(
            protocol_id=protocol.id,
            result_id=result_id,
            deviation_id=deviation_id,
            original_name=original_name,
            stored_name=f"{uuid4().hex}.bin",
            media_type=media_type,
            size_bytes=size,
            sha256=sha256,
            storage_uri=str(destination),
            created_by=context.user.id,
        )
        db.add(item)
        db.flush()
        record_audit(
            db,
            "attachment.created",
            "attachment",
            item.id,
            context.user.id,
            new_value=attachment_payload(item),
            request_id=context.request_id,
            device_id=context.session.device_id,
            site_id=protocol.site_id,
            domain=protocol.domain,
        )
        db.commit()
        return attachment_payload(item)
    finally:
        await file.close()
        if temporary.exists():
            temporary.unlink()


@router.get("")
def list_attachments(
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    items = db.scalars(
        select(Attachment)
        .where(Attachment.protocol_id == protocol.id, Attachment.deleted_at.is_(None))
        .order_by(Attachment.created_at)
    ).all()
    return [attachment_payload(item) for item in items]


@router.get("/{attachment_id}/content")
def download_attachment(
    attachment_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> FileResponse:
    item = db.get(Attachment, attachment_id)
    if item is None or item.deleted_at is not None or item.protocol_id is None:
        raise HTTPException(status_code=404, detail="Attachment not found")
    protocol = get_protocol(db, item.protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    path = Path(item.storage_uri)
    if not path.exists() or file_sha256(path) != item.sha256:
        record_audit(
            db,
            "attachment.integrity_failed",
            "attachment",
            item.id,
            context.user.id,
            request_id=context.request_id,
            site_id=protocol.site_id,
            domain=protocol.domain,
        )
        db.commit()
        raise HTTPException(status_code=409, detail="Attachment integrity failure")
    record_audit(
        db,
        "attachment.consulted",
        "attachment",
        item.id,
        context.user.id,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return FileResponse(
        path,
        media_type=item.media_type,
        filename=item.original_name,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )
