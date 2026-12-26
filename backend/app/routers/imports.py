from __future__ import annotations

import csv
import hashlib
import io
import json
import mimetypes
import os
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.db import get_db
from app.dependencies import AuthContext, authorize, authorize_any, get_auth_context
from app.models import Attachment, ImportBatch
from app.routers.attachments import attachment_payload, file_sha256, safe_filename
from app.routers.common import can, get_protocol
from app.schemas import ImportLink
from app.services.import_scopes import (
    decode_batch_cursor,
    encode_batch_cursor,
    sync_batch_scopes,
    visible_batches_condition,
)
from app.services.imports import (
    apply_asset_rows,
    extract_document,
    read_table,
    reconcile_asset_rows,
    validate_asset_rows,
)
from app.services.rate_limit import authenticated_rate_limit
from app.services.spreadsheet import spreadsheet_cell

router = APIRouter(prefix="/api/imports", tags=["imports"])
IMPORT_SUFFIXES = {".csv", ".xlsx", ".xlsm", ".docx", ".pdf", ".txt", ".json", ".xml"}


class ImportFailure(Exception):
    def __init__(self, report: dict[str, Any]) -> None:
        self.report = report
        super().__init__("Import validation failed")


def import_payload(batch: ImportBatch) -> dict[str, Any]:
    return {
        "id": str(batch.id),
        "original_name": batch.original_name,
        "sha256": batch.sha256,
        "kind": batch.kind,
        "mapping": batch.mapping,
        "status": batch.status,
        "total_rows": batch.total_rows,
        "success_count": batch.success_count,
        "error_count": batch.error_count,
        "report": batch.report,
        "created_by": str(batch.created_by),
        "created_at": batch.created_at.isoformat(),
    }


def require_batch(db: Session, batch_id: UUID) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Import not found")
    return batch


def can_read_batch(context: AuthContext, batch: ImportBatch) -> bool:
    scopes = batch.report.get("scopes", []) if isinstance(batch.report, dict) else []
    if not scopes:
        return can(context, "import.read", None, None)
    if not isinstance(scopes, list):
        return False
    for scope in scopes:
        if not isinstance(scope, dict):
            return False
        try:
            site_id = UUID(str(scope.get("site_id"))) if scope.get("site_id") else None
        except ValueError:
            return False
        domain = scope.get("domain")
        if not can(
            context,
            "import.read",
            site_id,
            domain if isinstance(domain, str) else None,
        ):
            return False
    return True


def batch_audit_scope(batch: ImportBatch) -> tuple[UUID | None, str | None]:
    scopes = batch.report.get("scopes", []) if isinstance(batch.report, dict) else []
    if not isinstance(scopes, list):
        return None, None
    for scope in scopes:
        if not isinstance(scope, dict):
            continue
        try:
            site_id = UUID(str(scope["site_id"])) if scope.get("site_id") else None
        except (KeyError, ValueError):
            continue
        domain = scope.get("domain")
        return site_id, domain if isinstance(domain, str) else None
    return None, None


def scopes_for_rows(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    scopes = {
        (str(row["site_id"]), str(row["domain"]))
        for row in rows
        if row.get("site_id") is not None and row.get("domain") is not None
    }
    return [{"site_id": site_id, "domain": domain} for site_id, domain in sorted(scopes)]


async def store_source(file: UploadFile, original_name: str) -> tuple[Path, str, int, str]:
    settings = get_settings()
    suffix = Path(original_name).suffix.lower()
    if suffix not in IMPORT_SUFFIXES:
        raise HTTPException(status_code=415, detail="Unsupported import format")
    temporary = settings.storage_path / "tmp" / f"{uuid4().hex}.import"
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
        destination = settings.storage_path / "imports" / sha256[:2] / f"{sha256}.bin"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if file_sha256(destination) != sha256:
                raise HTTPException(status_code=409, detail="Existing import integrity failure")
            temporary.unlink()
        else:
            os.replace(temporary, destination)
        media_type = mimetypes.guess_type(original_name)[0] or "application/octet-stream"
        return destination, sha256, size, media_type
    finally:
        await file.close()
        if temporary.exists():
            temporary.unlink()


def fail_batch(
    db: Session,
    batch_id: UUID,
    context: AuthContext,
    status: str,
    report: dict[str, Any],
) -> None:
    db.rollback()
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        return
    batch.status = status
    batch.report = report
    scopes = report.get("scopes", [])
    sync_batch_scopes(db, batch.id, scopes if isinstance(scopes, list) else [])
    errors = report.get("errors")
    batch.error_count = len(errors) if isinstance(errors, list) and errors else 1
    site_id, domain = batch_audit_scope(batch)
    record_audit(
        db,
        "import.failed",
        "import_batch",
        batch.id,
        context.user.id,
        new_value={"status": status, "report": report},
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
    )
    db.commit()


@router.post("", status_code=201)
async def create_import(
    file: UploadFile = File(...),
    kind: str = Form(..., pattern="^(assets|documents)$"),
    mapping: str = Form(default="{}"),
    dry_run: bool = Form(default=True),
    update_existing: bool = Form(default=False),
    protocol_id: UUID | None = Form(default=None),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    authorize_any(context, "import.create")
    original_name = safe_filename(file.filename or "import.bin")
    try:
        parsed_mapping = json.loads(mapping)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid mapping JSON") from exc
    if not isinstance(parsed_mapping, dict):
        raise HTTPException(status_code=422, detail="Mapping must be an object")
    destination, sha256, size, media_type = await store_source(file, original_name)
    batch = ImportBatch(
        original_name=original_name,
        sha256=sha256,
        storage_uri=str(destination),
        kind=kind,
        mapping=parsed_mapping,
        status="processing",
        report={"scopes": [], "size_bytes": size, "media_type": media_type},
        created_by=context.user.id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        "import.started",
        "import_batch",
        batch.id,
        context.user.id,
        new_value=import_payload(batch),
        request_id=context.request_id,
    )
    db.commit()
    batch_id = batch.id
    try:
        data = destination.read_bytes()
        if file_sha256(destination) != sha256:
            raise ValueError("Source integrity failure")
        if kind == "assets":
            rows = read_table(original_name, data)
            valid, errors = validate_asset_rows(db, rows, parsed_mapping, context, update_existing)
            scopes = scopes_for_rows(valid)
            if len(scopes) != 1:
                errors.append(
                    {"error": "Import batch must contain exactly one site and domain"}
                )
            report: dict[str, Any] = {
                "scopes": scopes,
                "errors": errors,
                "dry_run": dry_run,
                "source_sha256": sha256,
            }
            if errors:
                raise ImportFailure(report)
            with db.begin_nested():
                counts = apply_asset_rows(db, valid, context, context.request_id, dry_run)
                reconciliation = reconcile_asset_rows(
                    db, valid, context.request_id, dry_run
                )
                report["reconciliation"] = reconciliation
                if reconciliation["status"] == "discrepancy":
                    raise ImportFailure(report)
            report.update(counts)
            batch = require_batch(db, batch_id)
            batch.total_rows = len(rows)
            batch.success_count = len(valid) if not dry_run else 0
            batch.error_count = 0
            batch.status = "dry_run" if dry_run else "completed"
            batch.report = report
            sync_batch_scopes(db, batch.id, report.get("scopes", []))
            site_id, domain = batch_audit_scope(batch)
            record_audit(
                db,
                "import.completed",
                "import_batch",
                batch.id,
                context.user.id,
                new_value=import_payload(batch),
                request_id=context.request_id,
                site_id=site_id,
                domain=domain,
            )
            db.commit()
            return import_payload(batch)
        protocol = get_protocol(db, protocol_id) if protocol_id else None
        if protocol is not None:
            authorize(context, "attachment.create", protocol.site_id, protocol.domain)
        document = extract_document(original_name, data)
        report = {
            "scopes": [{"site_id": str(protocol.site_id), "domain": protocol.domain}]
            if protocol
            else [],
            "errors": [],
            "dry_run": dry_run,
            "source_sha256": sha256,
            "document": document,
            "protocol_id": str(protocol.id) if protocol else None,
        }
        attachment: Attachment | None = None
        if protocol is not None and not dry_run:
            attachment = Attachment(
                protocol_id=protocol.id,
                original_name=original_name,
                stored_name=f"{uuid4().hex}.bin",
                media_type=media_type,
                size_bytes=size,
                sha256=sha256,
                storage_uri=str(destination),
                created_by=context.user.id,
            )
            db.add(attachment)
            db.flush()
            report["attachment_id"] = str(attachment.id)
            record_audit(
                db,
                "attachment.imported",
                "attachment",
                attachment.id,
                context.user.id,
                new_value=attachment_payload(attachment),
                request_id=context.request_id,
                site_id=protocol.site_id,
                domain=protocol.domain,
            )
        stored_sha256 = file_sha256(destination)
        if dry_run:
            report["reconciliation"] = {
                "status": "dry_run",
                "source_rows": 1,
                "expected_rows": 1,
                "actual_rows": 0,
                "source_sha256": sha256,
            }
        else:
            linked = protocol is not None
            document_valid = stored_sha256 == sha256
            if protocol is not None and attachment is not None:
                document_valid = (
                    document_valid
                    and attachment.sha256 == sha256
                    and attachment.size_bytes == size
                )
            report["reconciliation"] = {
                "status": "reconciled" if document_valid else "discrepancy",
                "source_rows": 1,
                "expected_rows": 1,
                "actual_rows": 1 if document_valid else 0,
                "source_sha256": sha256,
                "actual_sha256": stored_sha256,
                "linked": linked,
            }
            if not document_valid:
                raise ImportFailure(report)
        batch = require_batch(db, batch_id)
        batch.total_rows = 1
        batch.success_count = 0 if dry_run else 1
        batch.error_count = 0
        batch.status = "dry_run" if dry_run else "completed"
        batch.report = report
        sync_batch_scopes(db, batch.id, report.get("scopes", []))
        record_audit(
            db,
            "import.completed",
            "import_batch",
            batch.id,
            context.user.id,
            new_value=import_payload(batch),
            request_id=context.request_id,
            site_id=protocol.site_id if protocol else None,
            domain=protocol.domain if protocol else None,
        )
        db.commit()
        return import_payload(batch)
    except ImportFailure as exc:
        status = "dry_run_with_errors" if dry_run else "failed"
        fail_batch(db, batch_id, context, status, exc.report)
        if not dry_run:
            raise HTTPException(status_code=422, detail=exc.report) from exc
        batch = require_batch(db, batch_id)
        return import_payload(batch)
    except HTTPException:
        fail_batch(
            db,
            batch_id,
            context,
            "failed",
            {"errors": [{"error": "Request rejected"}], "source_sha256": sha256},
        )
        raise
    except (ValueError, OSError) as exc:
        report = {"errors": [{"error": str(exc)}], "source_sha256": sha256, "dry_run": dry_run}
        fail_batch(db, batch_id, context, "dry_run_with_errors" if dry_run else "failed", report)
        if not dry_run:
            raise HTTPException(status_code=422, detail=report) from exc
        batch = require_batch(db, batch_id)
        return import_payload(batch)
    except Exception as exc:
        report = {
            "errors": [{"error": "Unexpected import failure"}],
            "source_sha256": sha256,
            "dry_run": dry_run,
        }
        fail_batch(db, batch_id, context, "failed", report)
        raise RuntimeError("Import execution failed") from exc


def import_page(
    db: Session, context: AuthContext, after: str | None, limit: int
) -> dict[str, Any]:
    authorize_any(context, "import.read")
    conditions = [visible_batches_condition(context)]
    if after:
        try:
            created_at, batch_id = decode_batch_cursor(after)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid import cursor") from exc
        conditions.append(
            or_(
                ImportBatch.created_at < created_at,
                and_(
                    ImportBatch.created_at == created_at,
                    ImportBatch.id < batch_id,
                ),
            )
        )
    rows = db.scalars(
        select(ImportBatch)
        .where(*conditions)
        .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
        .limit(limit + 1)
    ).all()
    has_more = len(rows) > limit
    batches = rows[:limit]
    return {
        "items": [import_payload(batch) for batch in batches],
        "has_more": has_more,
        "next_after": encode_batch_cursor(batches[-1]) if has_more and batches else None,
    }


@router.get("/page")
def list_import_page(
    after: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=200, ge=1, le=200),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    return import_page(db, context, after, limit)


@router.get("")
def list_imports(
    after: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=200, ge=1, le=200),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    result = import_page(db, context, after, limit)
    items: list[dict[str, Any]] = result["items"]
    return items


@router.get("/{batch_id}")
def get_import(
    batch_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "import.read")
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Import not found")
    if not can_read_batch(context, batch):
        raise HTTPException(status_code=403, detail="Permission denied")
    site_id, domain = batch_audit_scope(batch)
    record_audit(
        db,
        "import.consulted",
        "import_batch",
        batch.id,
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
    )
    db.commit()
    return import_payload(batch)


def reconciliation_details(
    db: Session, context: AuthContext, batch_id: UUID
) -> tuple[ImportBatch, dict[str, Any], UUID | None, str | None]:
    authorize_any(context, "import.read")
    batch = require_batch(db, batch_id)
    if not can_read_batch(context, batch):
        raise HTTPException(status_code=403, detail="Permission denied")
    reconciliation = batch.report.get("reconciliation")
    if not isinstance(reconciliation, dict):
        raise HTTPException(status_code=409, detail="Reconciliation is not available")
    site_id, domain = batch_audit_scope(batch)
    return batch, reconciliation, site_id, domain


@router.get("/{batch_id}/reconciliation")
def get_import_reconciliation(
    batch_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    batch, reconciliation, site_id, domain = reconciliation_details(db, context, batch_id)
    record_audit(
        db,
        "import.reconciliation_consulted",
        "import_batch",
        batch.id,
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
    )
    db.commit()
    return {
        "batch_id": str(batch.id),
        "batch_status": batch.status,
        "source_sha256": batch.sha256,
        "reconciliation": reconciliation,
    }


@router.get("/{batch_id}/reconciliation/export")
def export_import_reconciliation(
    batch_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> Response:
    batch, reconciliation, site_id, domain = reconciliation_details(db, context, batch_id)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["metric", "value"])
    writer.writerow(["batch_id", batch.id])
    writer.writerow(["batch_status", batch.status])
    writer.writerow(["source_file_sha256", batch.sha256])
    for key, value in reconciliation.items():
        rendered = (
            json.dumps(value, ensure_ascii=False, sort_keys=True)
            if isinstance(value, (dict, list))
            else value
        )
        writer.writerow([spreadsheet_cell(key), spreadsheet_cell(rendered)])
    record_audit(
        db,
        "import.reconciliation_exported",
        "import_batch",
        batch.id,
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
        details={"status": reconciliation.get("status")},
    )
    db.commit()
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=qserve-reconciliation-{batch.id}.csv",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{batch_id}/source")
def download_import_source(
    batch_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> FileResponse:
    authorize_any(context, "import.read")
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Import not found")
    if not can_read_batch(context, batch):
        raise HTTPException(status_code=403, detail="Permission denied")
    path = Path(batch.storage_uri)
    if not path.exists() or file_sha256(path) != batch.sha256:
        raise HTTPException(status_code=409, detail="Import source integrity failure")
    site_id, domain = batch_audit_scope(batch)
    record_audit(
        db,
        "import.source_consumed",
        "import_batch",
        batch.id,
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
    )
    db.commit()
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=batch.original_name,
        headers={"Content-Security-Policy": "sandbox; default-src 'none'"},
    )


@router.post("/{batch_id}/link", status_code=201)
def link_import(
    batch_id: UUID,
    payload: ImportLink,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "import.read")
    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.kind != "documents" or batch.status != "completed":
        raise HTTPException(status_code=409, detail="Completed document import required")
    if not can_read_batch(context, batch):
        raise HTTPException(status_code=403, detail="Permission denied")
    protocol = get_protocol(db, payload.protocol_id)
    authorize(context, "attachment.create", protocol.site_id, protocol.domain)
    path = Path(batch.storage_uri)
    if not path.exists() or file_sha256(path) != batch.sha256:
        raise HTTPException(status_code=409, detail="Import source integrity failure")
    attachment = Attachment(
        protocol_id=protocol.id,
        original_name=batch.original_name,
        stored_name=f"{uuid4().hex}.bin",
        media_type=mimetypes.guess_type(batch.original_name)[0] or "application/octet-stream",
        size_bytes=path.stat().st_size,
        sha256=batch.sha256,
        storage_uri=str(path),
        created_by=context.user.id,
    )
    db.add(attachment)
    db.flush()
    report = dict(batch.report)
    linked = list(report.get("linked_attachment_ids", []))
    linked.append(str(attachment.id))
    report["linked_attachment_ids"] = linked
    batch.report = report
    record_audit(
        db,
        "attachment.imported",
        "attachment",
        attachment.id,
        context.user.id,
        new_value=attachment_payload(attachment),
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    record_audit(
        db,
        "import.linked",
        "import_batch",
        batch.id,
        context.user.id,
        new_value={"protocol_id": str(protocol.id), "attachment_id": str(attachment.id)},
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return attachment_payload(attachment)
