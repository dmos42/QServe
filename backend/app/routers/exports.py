from __future__ import annotations

import csv
import io
import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db import get_db
from app.dependencies import AuthContext, authorize, authorize_any, get_auth_context
from app.models import Asset, Protocol
from app.routers.common import can
from app.routers.operations import dashboard_data
from app.services.spreadsheet import spreadsheet_cell

router = APIRouter(prefix="/api/exports", tags=["exports"])


def text_cell(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return spreadsheet_cell(ILLEGAL_CHARACTERS_RE.sub("", value))[:32767]


def csv_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([text_cell(value) for value in row])
    return output.getvalue().encode("utf-8-sig")


def xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append([text_cell(value) for value in row])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def export_response(kind: str, format: str, headers: list[str], rows: list[list[Any]]) -> Response:
    content = csv_bytes(headers, rows) if format == "csv" else xlsx_bytes(headers, rows)
    media_type = (
        "text/csv; charset=utf-8"
        if format == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename=qserve-{kind}.{format}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/assets")
def export_assets(
    site_id: UUID,
    format: str = Query(pattern="^(csv|xlsx)$"),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> Response:
    authorize(context, "asset.read", site_id)
    assets = db.scalars(
        select(Asset)
        .where(Asset.site_id == site_id, Asset.deleted_at.is_(None))
        .order_by(Asset.code)
    ).all()
    rows = [
        [
            asset.code,
            asset.name,
            asset.domain,
            asset.asset_type,
            str(asset.site_id),
            str(asset.parent_id) if asset.parent_id else None,
            str(asset.qualification_status),
            asset.qualification_due_at.isoformat() if asset.qualification_due_at else None,
            asset.calibration_valid_until.isoformat() if asset.calibration_valid_until else None,
            asset.version,
            json.dumps(asset.attributes, ensure_ascii=False),
        ]
        for asset in assets
        if can(context, "asset.read", asset.site_id, asset.domain)
    ]
    record_audit(
        db,
        "export.created",
        "export",
        "assets",
        context.user.id,
        new_value={"format": format, "count": len(rows)},
        request_id=context.request_id,
        site_id=site_id,
    )
    db.commit()
    return export_response(
        "assets",
        format,
        [
            "code",
            "name",
            "domain",
            "asset_type",
            "site_id",
            "parent_id",
            "qualification_status",
            "qualification_due_at",
            "calibration_valid_until",
            "version",
            "attributes",
        ],
        rows,
    )


@router.get("/protocols")
def export_protocols(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    format: str = Query(pattern="^(csv|xlsx)$"),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> Response:
    authorize_any(context, "protocol.read")
    if site_id is not None:
        authorize(context, "protocol.read", site_id, domain)
    statement = select(Protocol).order_by(Protocol.code)
    if site_id is not None:
        statement = statement.where(Protocol.site_id == site_id)
    if domain is not None:
        statement = statement.where(Protocol.domain == domain)
    protocols = db.scalars(statement).all()
    rows = [
        [
            protocol.code,
            str(protocol.status),
            protocol.domain,
            str(protocol.asset_id),
            str(protocol.site_id),
            protocol.version,
            str(protocol.template_id),
            str(protocol.workflow_id) if protocol.workflow_id else None,
            str(protocol.created_by),
            protocol.started_at.isoformat() if protocol.started_at else None,
            protocol.closed_at.isoformat() if protocol.closed_at else None,
            protocol.content_hash,
            protocol.workflow_hash,
        ]
        for protocol in protocols
        if can(context, "protocol.read", protocol.site_id, protocol.domain)
    ]
    record_audit(
        db,
        "export.created",
        "export",
        "protocols",
        context.user.id,
        new_value={"format": format, "count": len(rows)},
        request_id=context.request_id,
        site_id=site_id,
    )
    db.commit()
    return export_response(
        "protocols",
        format,
        [
            "code",
            "status",
            "domain",
            "asset_id",
            "site_id",
            "version",
            "template_id",
            "workflow_id",
            "created_by",
            "started_at",
            "closed_at",
            "content_hash",
            "workflow_hash",
        ],
        rows,
    )


@router.get("/requalification")
def export_requalification(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=30, ge=0, le=365),
    format: str = Query(pattern="^(csv|xlsx)$"),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> Response:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    dashboard = dashboard_data(db, context, site_id, domain, days, limit=None)
    rows: list[list[Any]] = []
    for kind in ("requalification", "calibration"):
        for asset in dashboard[kind]:
            due = (
                asset["qualification_due_at"]
                if kind == "requalification"
                else asset["calibration_valid_until"]
            )
            rows.append(
                [
                    kind,
                    asset["code"],
                    asset["name"],
                    asset["domain"],
                    due,
                    asset["qualification_status"],
                ]
            )
    record_audit(
        db,
        "export.created",
        "export",
        "requalification",
        context.user.id,
        new_value={"format": format, "count": len(rows)},
        request_id=context.request_id,
        site_id=site_id,
    )
    db.commit()
    return export_response(
        "requalification",
        format,
        ["alert_type", "code", "name", "domain", "due_at", "qualification_status"],
        rows,
    )
