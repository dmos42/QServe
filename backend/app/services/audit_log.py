import csv
import io
import json
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Response
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.dependencies import AuthContext, authorize_any, authorize_site
from app.models import AuditEvent
from app.services.scopes import permission_scope, requested_scope
from app.services.spreadsheet import spreadsheet_cell

CRITICAL_ACTION_PREFIXES = (
    "auth.",
    "user.",
    "user_role.",
    "role.",
    "signature.",
    "protocol.",
    "deviation.",
    "report.",
    "result.",
    "workflow",
    "template.",
    "asset.",
    "attachment.integrity_failed",
    "raw_data.imported",
    "raw_data.rejected",
    "inspection.dossier_exported",
    "offline_",
    "sync.",
    "import.",
    "backup.",
    "restore.",
    "access_review.",
    "site.created",
    "requalification.evaluated",
    "export.created",
    "audit.exported",
)


def domain_column() -> Any:
    return AuditEvent.details["domain"].as_string()


def audit_payload(item: AuditEvent) -> dict[str, Any]:
    details = item.details if isinstance(item.details, dict) else {}
    domain = details.get("domain")
    return {
        "id": item.id,
        "event_id": str(item.event_id),
        "occurred_at": item.occurred_at.isoformat(),
        "user_id": str(item.user_id) if item.user_id else None,
        "site_id": str(item.site_id) if item.site_id else None,
        "domain": domain if isinstance(domain, str) else None,
        "entity_type": item.entity_type,
        "entity_id": item.entity_id,
        "action": item.action,
        "old_value": item.old_value,
        "new_value": item.new_value,
        "reason": item.reason,
        "device_id": item.device_id,
        "request_id": item.request_id,
        "details": item.details,
        "previous_hash": item.previous_hash,
        "hash": item.hash,
    }


def authorize_audit(context: AuthContext, site_id: UUID | None) -> None:
    authorize_any(context, "audit.read")
    if site_id is not None:
        authorize_site(context, "audit.read", site_id)


def filters(
    context: AuthContext,
    site_id: UUID | None,
    domain: str | None,
    entity_type: str | None,
    entity_id: str | None,
    action: str | None,
    critical: bool,
) -> list[Any]:
    conditions = [
        permission_scope(context, "audit.read", AuditEvent.site_id, domain_column()),
        *requested_scope(site_id, domain, AuditEvent.site_id, domain_column()),
    ]
    if entity_type is not None:
        conditions.append(AuditEvent.entity_type == entity_type)
    if entity_id is not None:
        conditions.append(AuditEvent.entity_id == entity_id)
    if action is not None:
        conditions.append(AuditEvent.action == action)
    if critical:
        conditions.append(
            or_(
                *[
                    AuditEvent.action.like(f"{prefix}%")
                    for prefix in CRITICAL_ACTION_PREFIXES
                ]
            )
        )
    return conditions


def audit_page(
    db: Session,
    context: AuthContext,
    site_id: UUID | None,
    domain: str | None,
    entity_type: str | None,
    entity_id: str | None,
    action: str | None,
    critical: bool,
    after: int | None,
    limit: int,
) -> dict[str, Any]:
    authorize_audit(context, site_id)
    conditions = filters(
        context, site_id, domain, entity_type, entity_id, action, critical
    )
    if after is not None:
        conditions.append(AuditEvent.id < after)
    rows = db.scalars(
        select(AuditEvent)
        .where(*conditions)
        .order_by(AuditEvent.id.desc())
        .limit(limit + 1)
    ).all()
    has_more = len(rows) > limit
    events = rows[:limit]
    return {
        "events": [audit_payload(item) for item in events],
        "has_more": has_more,
        "next_after": str(events[-1].id) if has_more and events else None,
    }


def export_audit(
    db: Session,
    context: AuthContext,
    site_id: UUID | None,
    domain: str | None,
    entity_type: str | None,
    entity_id: str | None,
    action: str | None,
    critical: bool,
) -> Response:
    if not critical and (entity_type is None or entity_id is None):
        raise HTTPException(
            status_code=422,
            detail="entity_type and entity_id are required unless critical=true",
        )
    authorize_audit(context, site_id)
    conditions = filters(
        context, site_id, domain, entity_type, entity_id, action, critical
    )
    events: list[AuditEvent] = []
    cursor = 0
    while True:
        page = db.scalars(
            select(AuditEvent)
            .where(*conditions, AuditEvent.id > cursor)
            .order_by(AuditEvent.id)
            .limit(500)
        ).all()
        events.extend(page)
        if len(page) < 500:
            break
        cursor = page[-1].id
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "id",
            "event_id",
            "occurred_at",
            "user_id",
            "site_id",
            "domain",
            "entity_type",
            "entity_id",
            "action",
            "old_value",
            "new_value",
            "reason",
            "request_id",
            "device_id",
            "details",
            "previous_hash",
            "hash",
        ]
    )
    for item in events:
        payload = audit_payload(item)
        writer.writerow(
            [
                item.id,
                item.event_id,
                item.occurred_at.isoformat(),
                item.user_id,
                item.site_id,
                spreadsheet_cell(payload["domain"]),
                spreadsheet_cell(item.entity_type),
                spreadsheet_cell(item.entity_id),
                spreadsheet_cell(item.action),
                spreadsheet_cell(
                    json.dumps(item.old_value, ensure_ascii=False, sort_keys=True)
                    if item.old_value is not None
                    else None
                ),
                spreadsheet_cell(
                    json.dumps(item.new_value, ensure_ascii=False, sort_keys=True)
                    if item.new_value is not None
                    else None
                ),
                spreadsheet_cell(item.reason),
                spreadsheet_cell(item.request_id),
                spreadsheet_cell(item.device_id),
                spreadsheet_cell(
                    json.dumps(item.details, ensure_ascii=False, sort_keys=True)
                ),
                item.previous_hash,
                item.hash,
            ]
        )
    record_audit(
        db,
        "audit.exported",
        "audit",
        "critical" if critical else f"{entity_type}:{entity_id}",
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
        details={"count": len(events), "critical": critical},
    )
    db.commit()
    filename = "audit-critical.csv" if critical else f"audit-{entity_type}-{entity_id}.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "X-Content-Type-Options": "nosniff",
        },
    )
