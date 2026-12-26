from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from docx import Document
from fastapi import HTTPException
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.canonical import canonical_json
from app.dependencies import AuthContext, authorize
from app.models import Asset, AuditEvent, QualificationStatus, Site, alert_thresholds, utcnow
from app.schemas import AssetCreate, AssetUpdate, asset_payload

MAX_IMPORT_ROWS = 10_000
MAX_EXTRACTED_CHARACTERS = 1_000_000
ASSET_FIELDS = (
    "site_id",
    "site_code",
    "parent_id",
    "parent_code",
    "asset_type",
    "code",
    "name",
    "domain",
    "qualification_status",
    "qualification_due_at",
    "calibration_valid_until",
    "requalification_months",
    "risk_class",
    "alert_thresholds",
    "attributes",
    "version",
    "change_reason",
)


def sha256_data(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    result = str(value).strip()
    return result or None


def _rows_from_csv(data: bytes) -> list[dict[str, Any]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV must be UTF-8") from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or any(not name or not name.strip() for name in reader.fieldnames):
        raise ValueError("CSV headers are required")
    if len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError("CSV headers must be unique")
    return [dict(row) for row in reader]


def _rows_from_excel(data: bytes) -> list[dict[str, Any]]:
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError("Invalid Excel workbook") from exc
    try:
        sheet = workbook.active
        values = sheet.iter_rows(values_only=True)
        try:
            headers = [_text(value) for value in next(values)]
        except StopIteration as exc:
            raise ValueError("Excel workbook is empty") from exc
        if not headers or any(not header for header in headers):
            raise ValueError("Excel headers are required")
        if len(set(headers)) != len(headers):
            raise ValueError("Excel headers must be unique")
        rows: list[dict[str, Any]] = []
        for values_row in values:
            rows.append(
                {str(header): value for header, value in zip(headers, values_row, strict=False)}
            )
            if len(rows) > MAX_IMPORT_ROWS:
                raise ValueError("Too many import rows")
        return rows
    finally:
        workbook.close()


def read_table(filename: str, data: bytes) -> list[dict[str, Any]]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        rows = _rows_from_csv(data)
    elif suffix in {".xlsx", ".xlsm"}:
        rows = _rows_from_excel(data)
    else:
        raise ValueError("Asset imports require CSV, XLSX or XLSM")
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValueError("Too many import rows")
    return rows


def _mapping(mapping: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for field in ASSET_FIELDS:
        value = mapping.get(field, field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid mapping for {field}")
        result[field] = value
    return result


def _datetime_value(value: Any, field: str) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        raise ValueError(f"{field} must include a timezone")
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Invalid {field}") from exc
    else:
        raise ValueError(f"Invalid {field}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed


def _attributes(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("attributes must be a JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("attributes must be a JSON object")
    return value


def _alert_thresholds(value: Any) -> list[int]:
    if value is None or value == "":
        return alert_thresholds()
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = [item.strip() for item in value.split(",") if item.strip()]
    if not isinstance(value, list):
        raise ValueError("alert_thresholds must be a JSON list or comma-separated days")
    return [int(item) for item in value]


def _uuid(value: Any, field: str) -> UUID | None:
    if value is None or value == "":
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid {field}") from exc


def _row_value(row: dict[str, Any], fields: dict[str, str], field: str) -> Any:
    return row.get(fields[field])


def validate_asset_rows(
    db: Session,
    rows: list[dict[str, Any]],
    mapping: dict[str, Any],
    context: AuthContext,
    update_existing: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    fields = _mapping(mapping)
    sites = db.scalars(select(Site).where(Site.active.is_(True))).all()
    sites_by_code = {site.code.upper(): site for site in sites}
    sites_by_id = {str(site.id): site for site in sites}
    existing = {
        asset.code.upper(): asset
        for asset in db.scalars(select(Asset).where(Asset.deleted_at.is_(None))).all()
    }
    valid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for index, row in enumerate(rows, start=2):
        try:
            code = _text(_row_value(row, fields, "code"))
            name = _text(_row_value(row, fields, "name"))
            domain = _text(_row_value(row, fields, "domain"))
            asset_type = _text(_row_value(row, fields, "asset_type"))
            if not code or not name or not domain or not asset_type:
                raise ValueError("code, name, domain and asset_type are required")
            code = code.upper()
            if code in seen_codes:
                raise ValueError("Duplicate code in import")
            seen_codes.add(code)
            site_ref = _text(_row_value(row, fields, "site_id")) or _text(
                _row_value(row, fields, "site_code")
            )
            site = sites_by_id.get(site_ref or "") or sites_by_code.get((site_ref or "").upper())
            if site is None:
                raise ValueError("Unknown or inactive site")
            current = existing.get(code)
            if current is not None and not update_existing:
                raise ValueError("Asset code already exists")
            if current is not None and (
                current.site_id != site.id
                or current.domain != domain
                or current.asset_type != asset_type
            ):
                raise ValueError("site, domain and asset_type cannot change during import")
            status_value = (
                _text(_row_value(row, fields, "qualification_status"))
                or QualificationStatus.NOT_QUALIFIED.value
            )
            status = QualificationStatus(status_value)
            attributes = _attributes(_row_value(row, fields, "attributes"))
            months_value = _row_value(row, fields, "requalification_months")
            requalification_months = int(months_value) if months_value is not None else None
            risk_class = _text(_row_value(row, fields, "risk_class"))
            risk_class = risk_class.lower() if risk_class else None
            thresholds = _alert_thresholds(_row_value(row, fields, "alert_thresholds"))
            parent_id = _uuid(_row_value(row, fields, "parent_id"), "parent_id")
            parent_code = _text(_row_value(row, fields, "parent_code"))
            parent_code = parent_code.upper() if parent_code else None
            if parent_id is not None and parent_code is not None:
                raise ValueError("parent_id and parent_code are mutually exclusive")
            normalized: dict[str, Any] = {
                "row": index,
                "site_id": site.id,
                "site_code": site.code,
                "parent_id": parent_id,
                "parent_code": parent_code,
                "asset_type": asset_type,
                "code": code,
                "name": name,
                "domain": domain,
                "qualification_status": status,
                "qualification_due_at": _datetime_value(
                    _row_value(row, fields, "qualification_due_at"), "qualification_due_at"
                ),
                "calibration_valid_until": _datetime_value(
                    _row_value(row, fields, "calibration_valid_until"), "calibration_valid_until"
                ),
                "requalification_months": requalification_months,
                "risk_class": risk_class,
                "alert_thresholds": thresholds,
                "attributes": attributes,
                "current": current,
                "base_version": current.version if current is not None else 0,
            }
            if current is not None:
                version = int(_row_value(row, fields, "version") or 0)
                reason = _text(_row_value(row, fields, "change_reason"))
                update = AssetUpdate.model_validate(
                    {
                        "version": version,
                        "name": name,
                        "parent_id": str(parent_id) if parent_id else None,
                        "qualification_due_at": normalized["qualification_due_at"],
                        "calibration_valid_until": normalized["calibration_valid_until"],
                        "requalification_months": requalification_months,
                        "risk_class": risk_class,
                        "alert_thresholds": thresholds,
                        "attributes": attributes,
                        "change_reason": reason or "",
                    }
                )
                if update.version != current.version:
                    raise ValueError("Asset version conflict")
                authorize(context, "asset.update", current.site_id, current.domain)
                normalized["update"] = update
            else:
                create = AssetCreate.model_validate(
                    {
                        "site_id": str(site.id),
                        "parent_id": str(parent_id) if parent_id else None,
                        "asset_type": asset_type,
                        "code": code,
                        "name": name,
                        "domain": domain,
                        "qualification_due_at": normalized["qualification_due_at"],
                        "calibration_valid_until": normalized["calibration_valid_until"],
                        "requalification_months": requalification_months,
                        "risk_class": risk_class,
                        "alert_thresholds": thresholds,
                        "attributes": attributes,
                    }
                )
                authorize(context, "asset.create", site.id, domain)
                normalized["create"] = create
            valid.append(normalized)
        except (ValueError, TypeError, HTTPException) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            errors.append(
                {"row": index, "code": _text(row.get(fields["code"])), "error": str(detail)}
            )
    _validate_parents(valid, existing, errors)
    return valid, errors


def _validate_parents(
    rows: list[dict[str, Any]],
    existing: dict[str, Asset],
    errors: list[dict[str, Any]],
) -> None:
    by_code = {str(row["code"]): row for row in rows}
    existing_by_id = {str(asset.id): asset for asset in existing.values()}
    parent_by_code: dict[str, str | None] = {}
    for code, asset in existing.items():
        parent = existing_by_id.get(str(asset.parent_id)) if asset.parent_id else None
        parent_by_code[code] = parent.code.upper() if parent else None
    for row in rows:
        code = str(row["code"])
        parent_code = row.get("parent_code")
        parent_id = row.get("parent_id")
        parent_by_code[code] = None
        if parent_code:
            parent_row = by_code.get(str(parent_code))
            if parent_row is row:
                errors.append(
                    {
                        "row": row["row"],
                        "code": code,
                        "error": "Asset cannot be its own parent",
                    }
                )
                continue
            if parent_row is not None:
                if parent_row["site_id"] != row["site_id"]:
                    errors.append(
                        {
                            "row": row["row"],
                            "code": code,
                            "error": "Parent site mismatch",
                        }
                    )
                    continue
                row["parent_code_resolved"] = str(parent_code)
                parent_by_code[code] = str(parent_code)
                continue
            parent = existing.get(str(parent_code))
            if parent is None:
                errors.append(
                    {"row": row["row"], "code": code, "error": "Unknown parent_code"}
                )
                continue
        else:
            parent = existing_by_id.get(str(parent_id)) if parent_id is not None else None
            if parent_id is not None and parent is None:
                errors.append(
                    {"row": row["row"], "code": code, "error": "Unknown parent_id"}
                )
                continue
        if parent is not None:
            if parent.site_id != row["site_id"]:
                errors.append(
                    {"row": row["row"], "code": code, "error": "Parent site mismatch"}
                )
                continue
            if row.get("current") is parent:
                errors.append(
                    {
                        "row": row["row"],
                        "code": code,
                        "error": "Asset cannot be its own parent",
                    }
                )
                continue
            row["parent_resolved"] = parent
            parent_by_code[code] = parent.code.upper()
    states: dict[str, int] = {}
    for row in rows:
        path: list[str] = []
        current = str(row["code"])
        while current and states.get(current, 0) == 0:
            states[current] = 1
            path.append(current)
            current = parent_by_code.get(current) or ""
        if current and states.get(current) == 1:
            errors.append(
                {"row": row["row"], "code": row["code"], "error": "Parent cycle detected"}
            )
        for code in path:
            states[code] = 2


def apply_asset_rows(
    db: Session,
    rows: list[dict[str, Any]],
    context: AuthContext,
    request_id: str,
    dry_run: bool,
) -> dict[str, Any]:
    created = 0
    updated = 0
    if not dry_run:
        for row in rows:
            current: Asset | None = row["current"]
            if current is None:
                create: AssetCreate = row["create"]
                asset = Asset(
                    site_id=create.site_id,
                    parent_id=create.parent_id,
                    asset_type=create.asset_type,
                    code=create.code.upper(),
                    name=create.name,
                    domain=create.domain,
                    qualification_status=row["qualification_status"],
                    qualification_due_at=create.qualification_due_at,
                    calibration_valid_until=create.calibration_valid_until,
                    requalification_months=create.requalification_months,
                    risk_class=create.risk_class,
                    alert_thresholds=alert_thresholds(create.alert_thresholds),
                    attributes=create.attributes,
                    created_by=context.user.id,
                )
                db.add(asset)
                db.flush()
                row["asset"] = asset
                created += 1
            else:
                update: AssetUpdate = row["update"]
                before = asset_payload(current)
                current.name = update.name or current.name
                current.parent_id = update.parent_id
                current.qualification_due_at = update.qualification_due_at
                current.calibration_valid_until = update.calibration_valid_until
                current.requalification_months = update.requalification_months
                current.risk_class = update.risk_class
                current.alert_thresholds = alert_thresholds(update.alert_thresholds)
                current.attributes = update.attributes or {}
                current.version += 1
                updated += 1
                row["asset"] = current
                row["audit_old_value"] = before
        rows_by_code = {str(row["code"]): row for row in rows}
        for row in rows:
            item_asset: Asset = row["asset"]
            parent_code = row.get("parent_code_resolved")
            parent_row = rows_by_code.get(str(parent_code)) if parent_code else None
            parent = parent_row.get("asset") if parent_row else row.get("parent_resolved")
            item_asset.parent_id = parent.id if parent is not None else None
        db.flush()
        for row in rows:
            audited_asset: Asset = row["asset"]
            existing: Asset | None = row["current"]
            if existing is None:
                record_audit(
                    db,
                    "asset.imported",
                    "asset",
                    audited_asset.id,
                    context.user.id,
                    new_value=asset_payload(audited_asset),
                    request_id=request_id,
                    site_id=audited_asset.site_id,
                    domain=audited_asset.domain,
                )
            else:
                change: AssetUpdate = row["update"]
                record_audit(
                    db,
                    "asset.imported_update",
                    "asset",
                    audited_asset.id,
                    context.user.id,
                    old_value=row["audit_old_value"],
                    new_value=asset_payload(audited_asset),
                    reason=change.change_reason,
                    request_id=request_id,
                    site_id=audited_asset.site_id,
                    domain=audited_asset.domain,
                )
    return {
        "created": created,
        "updated": updated,
        "would_create": sum(1 for row in rows if row["current"] is None),
        "would_update": sum(1 for row in rows if row["current"] is not None),
    }


def _hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _expected_parent_id(
    row: dict[str, Any], rows_by_code: dict[str, dict[str, Any]]
) -> UUID | None:
    parent_code = row.get("parent_code_resolved")
    if parent_code:
        parent_row = rows_by_code.get(str(parent_code))
        parent = parent_row.get("asset") if parent_row else row.get("parent_resolved")
    else:
        parent = row.get("parent_resolved")
    return parent.id if parent is not None else None


def _expected_asset_payload(
    row: dict[str, Any], rows_by_code: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    policy = row["create"] if row["current"] is None else row["update"]
    parent_id = _expected_parent_id(row, rows_by_code)
    return {
        "site_id": str(row["site_id"]),
        "parent_id": str(parent_id) if parent_id else None,
        "asset_type": row["asset_type"],
        "code": row["code"],
        "name": row["name"],
        "domain": row["domain"],
        "qualification_status": row["qualification_status"].value,
        "qualification_due_at": _iso(row["qualification_due_at"]),
        "calibration_valid_until": _iso(row["calibration_valid_until"]),
        "requalification_months": policy.requalification_months,
        "risk_class": policy.risk_class,
        "alert_thresholds": alert_thresholds(policy.alert_thresholds),
        "attributes": policy.attributes or {},
        "version": int(row["base_version"]) + 1,
        "deleted_at": None,
    }


def reconcile_asset_rows(
    db: Session,
    rows: list[dict[str, Any]],
    request_id: str,
    dry_run: bool,
) -> dict[str, Any]:
    would_create = sum(1 for row in rows if row["current"] is None)
    would_update = len(rows) - would_create
    if dry_run:
        return {
            "status": "dry_run",
            "algorithm": "qserve-asset-reconciliation-1",
            "source_rows": len(rows),
            "expected_rows": len(rows),
            "actual_rows": 0,
            "audited_rows": 0,
            "would_create": would_create,
            "would_update": would_update,
        }
    rows_by_code = {str(row["code"]): row for row in rows}
    entries: list[dict[str, Any]] = []
    missing_codes: list[str] = []
    mismatched_codes: list[dict[str, str]] = []
    expected_ids: set[str] = set()
    for row in sorted(rows, key=lambda item: str(item["code"])):
        code = str(row["code"])
        expected = _expected_asset_payload(row, rows_by_code)
        expected_hash = _hash(expected)
        asset_id = row["asset"].id
        expected_ids.add(str(asset_id))
        actual = db.scalars(
            select(Asset)
            .where(Asset.id == asset_id)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if actual is None:
            missing_codes.append(code)
            entries.append({"code": code, "expected": expected_hash, "actual": None})
            continue
        payload = asset_payload(actual)
        actual_subset = {
            key: payload[key]
            for key in (
                "site_id",
                "parent_id",
                "asset_type",
                "code",
                "name",
                "domain",
                "qualification_status",
                "qualification_due_at",
                "calibration_valid_until",
                "requalification_months",
                "risk_class",
                "alert_thresholds",
                "attributes",
                "version",
                "deleted_at",
            )
        }
        actual_hash = _hash(actual_subset)
        entries.append({"code": code, "expected": expected_hash, "actual": actual_hash})
        if actual_hash != expected_hash:
            mismatched_codes.append(
                {"code": code, "expected_sha256": expected_hash, "actual_sha256": actual_hash}
            )
    audited_ids = list(
        db.scalars(
            select(AuditEvent.entity_id).where(
                AuditEvent.request_id == request_id,
                AuditEvent.action.in_(["asset.imported", "asset.imported_update"]),
            )
        ).all()
    )
    audited_id_set = set(audited_ids)
    unexpected_ids = sorted(audited_id_set - expected_ids)
    missing_audit_ids = expected_ids - audited_id_set
    audit_matches = len(audited_ids) == len(rows) and audited_id_set == expected_ids
    unexpected_assets = (
        db.scalars(select(Asset).where(Asset.id.in_(unexpected_ids))).all()
        if unexpected_ids
        else []
    )
    expected_root = _hash(
        [{"code": entry["code"], "sha256": entry["expected"]} for entry in entries]
    )
    actual_root = _hash(
        [{"code": entry["code"], "sha256": entry["actual"]} for entry in entries]
    )
    status = (
        "reconciled"
        if not missing_codes and not mismatched_codes and audit_matches
        else "discrepancy"
    )
    return {
        "status": status,
        "algorithm": "qserve-asset-reconciliation-1",
        "source_rows": len(rows),
        "expected_rows": len(rows),
        "actual_rows": len(rows) - len(missing_codes),
        "audited_rows": len(audited_ids),
        "unique_audited_rows": len(audited_id_set),
        "duplicate_audit_rows": len(audited_ids) - len(audited_id_set),
        "created": would_create,
        "updated": would_update,
        "expected_root_sha256": expected_root,
        "actual_root_sha256": actual_root,
        "missing_codes": missing_codes,
        "mismatched_codes": mismatched_codes,
        "unexpected_codes": sorted(asset.code for asset in unexpected_assets),
        "missing_audit_codes": sorted(
            str(row["code"])
            for row in rows
            if str(row["asset"].id) in missing_audit_ids
        ),
        "audit_count_matches": audit_matches,
        "verified_at": utcnow().isoformat(),
    }


def extract_document(filename: str, data: bytes) -> dict[str, Any]:
    suffix = Path(filename).suffix.lower()
    text = ""
    metadata: dict[str, Any] = {"format": suffix.lstrip(".") or "unknown"}
    if suffix == ".docx":
        try:
            document = Document(io.BytesIO(data))
        except Exception as exc:
            raise ValueError("Invalid Word document") from exc
        paragraphs = [paragraph.text for paragraph in document.paragraphs]
        tables = [
            [cell.text for row in table.rows for cell in row.cells] for table in document.tables
        ]
        text = "\n".join(paragraphs + ["\t".join(row) for table in tables for row in table])
        metadata["paragraphs"] = len(document.paragraphs)
        metadata["tables"] = len(document.tables)
    elif suffix == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise ValueError("Encrypted PDF is not supported")
            pages = []
            for page in reader.pages[:1000]:
                pages.append(page.extract_text() or "")
                if sum(len(item) for item in pages) > MAX_EXTRACTED_CHARACTERS:
                    raise ValueError("Extracted document is too large")
            text = "\n".join(pages)
            metadata["pages"] = len(reader.pages)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("Invalid PDF document") from exc
    elif suffix in {".xlsx", ".xlsm", ".csv"}:
        rows = read_table(filename, data)
        text = "\n".join(" | ".join(_text(value) or "" for value in row.values()) for row in rows)
        metadata["rows"] = len(rows)
    elif suffix in {".txt", ".json", ".xml", ".csv"}:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Document text must be UTF-8") from exc
    else:
        raise ValueError("Unsupported document format")
    if len(text) > MAX_EXTRACTED_CHARACTERS:
        raise ValueError("Extracted document is too large")
    metadata.update(
        {"characters": len(text), "text_sha256": sha256_data(text.encode()), "preview": text[:500]}
    )
    return metadata
