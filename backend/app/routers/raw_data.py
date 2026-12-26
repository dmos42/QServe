from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.canonical import canonical_json
from app.config import get_settings
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import Attachment, ProtocolResult, RawDataSet
from app.routers.attachments import attachment_payload, file_sha256, safe_filename
from app.routers.common import get_protocol
from app.routers.imports import store_source
from app.services.rate_limit import authenticated_rate_limit
from app.services.raw_data import parse_raw_data

router = APIRouter(prefix="/api/raw-data", tags=["raw-data"])


def raw_payload(item: RawDataSet) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "protocol_id": str(item.protocol_id),
        "result_id": str(item.result_id) if item.result_id else None,
        "attachment_id": str(item.attachment_id),
        "format": item.format,
        "unit": item.unit,
        "records_sha256": item.records_sha256,
        "record_count": item.record_count,
        "metadata": item.raw_metadata,
        "created_by": str(item.created_by),
        "created_at": item.created_at.isoformat(),
    }


def write_records(records: list[dict[str, Any]]) -> tuple[Path, str]:
    settings = get_settings()
    digest = hashlib.sha256()
    temporary = settings.storage_path / "tmp" / f"{uuid4().hex}.raw-records"
    temporary.parent.mkdir(parents=True, exist_ok=True)
    try:
        with temporary.open("xb") as target:
            for record in records:
                line = canonical_json(record) + b"\n"
                digest.update(line)
                target.write(line)
            target.flush()
            os.fsync(target.fileno())
        sha256 = digest.hexdigest()
        destination = settings.storage_path / "raw-data" / sha256[:2] / f"{sha256}.jsonl"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if file_sha256(destination) != sha256:
                raise RuntimeError("Existing raw data integrity failure")
            temporary.unlink()
        else:
            os.replace(temporary, destination)
        return destination, sha256
    finally:
        if temporary.exists():
            temporary.unlink()


@router.get("")
def list_raw_data(
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    items = db.scalars(
        select(RawDataSet)
        .where(RawDataSet.protocol_id == protocol.id)
        .order_by(RawDataSet.created_at.desc())
    ).all()
    return [raw_payload(item) for item in items]


@router.post("", status_code=201)
async def create_raw_data(
    protocol_id: UUID = Form(...),
    file: UploadFile = File(...),
    result_id: UUID | None = Form(default=None),
    format: str = Form(..., pattern="^(csv|json|xml)$"),
    unit: str = Form(..., min_length=1, max_length=40),
    timestamp_column: str = Form(default="timestamp", max_length=120),
    value_column: str = Form(default="value", max_length=120),
    unit_column: str = Form(default="unit", max_length=120),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "attachment.create", protocol.site_id, protocol.domain)
    if result_id is not None:
        result = db.get(ProtocolResult, result_id)
        if result is None or result.protocol_id != protocol.id:
            raise HTTPException(status_code=422, detail="Invalid raw data result link")
    original_name = safe_filename(file.filename or f"raw.{format}")
    destination, source_sha256, size, media_type = await store_source(file, original_name)
    try:
        records, metadata = parse_raw_data(
            original_name,
            destination.read_bytes(),
            format,
            unit,
            timestamp_column,
            value_column,
            unit_column,
        )
        records_path, records_sha256 = write_records(records)
        attachment = Attachment(
            protocol_id=protocol.id,
            result_id=result_id,
            original_name=original_name,
            stored_name=f"{uuid4().hex}.bin",
            media_type=media_type,
            size_bytes=size,
            sha256=source_sha256,
            storage_uri=str(destination),
            created_by=context.user.id,
        )
        db.add(attachment)
        db.flush()
        item = RawDataSet(
            protocol_id=protocol.id,
            result_id=result_id,
            attachment_id=attachment.id,
            format=format,
            unit=metadata["unit"],
            records_uri=str(records_path),
            records_sha256=records_sha256,
            record_count=len(records),
            raw_metadata={**metadata, "source_sha256": source_sha256, "source_size_bytes": size},
            created_by=context.user.id,
        )
        db.add(item)
        db.flush()
        record_audit(
            db,
            "raw_data.imported",
            "raw_data",
            item.id,
            context.user.id,
            new_value={**raw_payload(item), "attachment": attachment_payload(attachment)},
            request_id=context.request_id,
            device_id=context.session.device_id,
            site_id=protocol.site_id,
            domain=protocol.domain,
        )
        db.commit()
        return raw_payload(item)
    except ValueError as exc:
        db.rollback()
        record_audit(
            db,
            "raw_data.rejected",
            "raw_data",
            source_sha256,
            context.user.id,
            new_value={"error": str(exc), "source_sha256": source_sha256},
            request_id=context.request_id,
            site_id=protocol.site_id,
            domain=protocol.domain,
        )
        db.commit()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("/{item_id}")
def get_raw_data(
    item_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    item = db.get(RawDataSet, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Raw data set not found")
    protocol = get_protocol(db, item.protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    record_audit(
        db,
        "raw_data.consulted",
        "raw_data",
        item.id,
        context.user.id,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return raw_payload(item)


@router.get("/{item_id}/records")
def get_raw_records(
    item_id: UUID,
    offset: int = 0,
    limit: int = 1000,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    if offset < 0 or limit < 1 or limit > 1000:
        raise HTTPException(status_code=422, detail="Invalid pagination")
    item = db.get(RawDataSet, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Raw data set not found")
    protocol = get_protocol(db, item.protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    path = Path(item.records_uri)
    if not path.exists() or file_sha256(path) != item.records_sha256:
        raise HTTPException(status_code=409, detail="Raw data integrity failure")
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as source:
        for index, line in enumerate(source):
            if index < offset:
                continue
            if len(records) >= limit:
                break
            records.append(json.loads(line))
    record_audit(
        db,
        "raw_data.records_consulted",
        "raw_data",
        item.id,
        context.user.id,
        new_value={"offset": offset, "limit": limit},
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return {
        "records": records,
        "offset": offset,
        "limit": limit,
        "total": item.record_count,
        "sha256": item.records_sha256,
    }


@router.get("/{item_id}/source")
def get_raw_source(
    item_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> FileResponse:
    item = db.get(RawDataSet, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Raw data set not found")
    protocol = get_protocol(db, item.protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    attachment = db.get(Attachment, item.attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="Raw data source not found")
    path = Path(attachment.storage_uri)
    if not path.exists() or file_sha256(path) != attachment.sha256:
        raise HTTPException(status_code=409, detail="Raw data source integrity failure")
    record_audit(
        db,
        "raw_data.source_consulted",
        "raw_data",
        item.id,
        context.user.id,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return FileResponse(
        path,
        media_type=attachment.media_type,
        filename=attachment.original_name,
        headers={"Content-Security-Policy": "sandbox; default-src 'none'"},
    )
