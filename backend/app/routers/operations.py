from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.config import get_settings
from app.db import get_db
from app.dependencies import (
    AuthContext,
    authorize,
    authorize_any,
    get_auth_context,
    user_has_permission,
)
from app.models import (
    Asset,
    Attachment,
    AuditEvent,
    Deviation,
    DeviationStatus,
    Notification,
    Protocol,
    ProtocolResult,
    Report,
    WorkflowTask,
    utcnow,
)
from app.routers.attachments import attachment_payload
from app.routers.common import can, get_protocol
from app.routers.protocols import deviation_payload
from app.schemas import asset_payload, protocol_payload, template_payload
from app.services.execution import result_payload
from app.services.notifications import (
    dispatch_pending,
    notification_payload,
    notify_requalification_batch,
)
from app.services.reports import report_payload
from app.services.scopes import permission_scope, requested_scope
from app.services.signatures import signature_payload
from app.services.traceability import (
    build_related_entities,
    load_related_audit_events,
    load_related_signatures,
)
from app.services.workflow_tasks import task_payload, workflow_payload

router = APIRouter(prefix="/api", tags=["operations"])


def audit_payload(item: AuditEvent) -> dict[str, Any]:
    return {
        "id": item.id,
        "event_id": str(item.event_id),
        "occurred_at": item.occurred_at.isoformat(),
        "user_id": str(item.user_id) if item.user_id else None,
        "site_id": str(item.site_id) if item.site_id else None,
        "entity_type": item.entity_type,
        "entity_id": item.entity_id,
        "action": item.action,
        "old_value": item.old_value,
        "new_value": item.new_value,
        "reason": item.reason,
        "device_id": item.device_id,
        "details": item.details,
        "previous_hash": item.previous_hash,
        "hash": item.hash,
    }


@router.get("/search")
def search(
    q: str = Query(min_length=1, max_length=200),
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    pattern = f"%{q}%"
    results: list[dict[str, Any]] = []
    assets = db.scalars(
        select(Asset)
        .where(
            Asset.deleted_at.is_(None),
            or_(Asset.code.ilike(pattern), Asset.name.ilike(pattern)),
            permission_scope(context, "asset.read", Asset.site_id, Asset.domain),
            *requested_scope(site_id, domain, Asset.site_id, Asset.domain),
        )
        .order_by(Asset.code)
        .limit(100)
    ).all()
    for asset in assets:
        if can(context, "asset.read", asset.site_id, asset.domain):
            results.append(
                {
                    "type": "asset",
                    "id": str(asset.id),
                    "code": asset.code,
                    "label": asset.name,
                    "scope": {"site_id": str(asset.site_id), "domain": asset.domain},
                    "record": asset_payload(asset),
                }
            )
    protocols = db.scalars(
        select(Protocol)
        .where(
            or_(
                Protocol.code.ilike(pattern),
                Protocol.domain.ilike(pattern),
                Protocol.status.ilike(pattern),
            ),
            permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
            *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
        )
        .order_by(Protocol.updated_at.desc())
        .limit(100)
    ).all()
    for protocol in protocols:
        if can(context, "protocol.read", protocol.site_id, protocol.domain):
            results.append(
                {
                    "type": "protocol",
                    "id": str(protocol.id),
                    "code": protocol.code,
                    "label": protocol.status,
                    "scope": {"site_id": str(protocol.site_id), "domain": protocol.domain},
                    "record": protocol_payload(protocol),
                }
            )
    deviations = db.scalars(
        select(Deviation)
        .join(Protocol, Deviation.protocol_id == Protocol.id)
        .options(joinedload(Deviation.protocol))
        .where(
            Deviation.description.ilike(pattern),
            permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
            *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
        )
        .order_by(Deviation.created_at.desc())
        .limit(100)
    ).all()
    for deviation in deviations:
        deviation_protocol = deviation.protocol
        if can(context, "protocol.read", deviation_protocol.site_id, deviation_protocol.domain):
            results.append(
                {
                    "type": "deviation",
                    "id": str(deviation.id),
                    "code": str(deviation.id),
                    "label": deviation.description[:200],
                    "scope": {
                        "site_id": str(deviation_protocol.site_id),
                        "domain": deviation_protocol.domain,
                    },
                    "record": deviation_payload(deviation),
                }
            )
    record_audit(
        db,
        "search.executed",
        "search",
        "all",
        context.user.id,
        new_value={"query": q, "count": len(results)},
        request_id=context.request_id,
        site_id=site_id,
        details={"domain": domain},
    )
    db.commit()
    return {"query": q, "count": len(results), "results": results[:200]}


@router.get("/inspection/protocols/{protocol_id}")
def inspection_protocol(
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "inspection.read", protocol.site_id, protocol.domain)
    results = db.scalars(
        select(ProtocolResult)
        .where(ProtocolResult.protocol_id == protocol.id)
        .order_by(ProtocolResult.step_key, ProtocolResult.version)
    ).all()
    deviations = db.scalars(
        select(Deviation).where(Deviation.protocol_id == protocol.id).order_by(Deviation.created_at)
    ).all()
    reports = db.scalars(
        select(Report).where(Report.protocol_id == protocol.id).order_by(Report.version)
    ).all()
    attachments = db.scalars(
        select(Attachment)
        .where(Attachment.protocol_id == protocol.id, Attachment.deleted_at.is_(None))
        .order_by(Attachment.created_at)
    ).all()
    tasks = db.scalars(
        select(WorkflowTask)
        .where(WorkflowTask.protocol_id == protocol.id)
        .order_by(WorkflowTask.stage, WorkflowTask.position, WorkflowTask.created_at)
    ).all()
    entities = build_related_entities(
        db,
        protocol,
        reports,
        user_has_permission(context.user, "audit.read", None, protocol.domain),
    )
    signatures = load_related_signatures(db, entities)
    events = load_related_audit_events(db, entities, signatures)
    snapshot = {
        "mode": "read_only",
        "protocol": protocol_payload(protocol),
        "asset": asset_payload(protocol.asset),
        "template": template_payload(protocol.template),
        "workflow": workflow_payload(protocol.workflow) if protocol.workflow else None,
        "results": [result_payload(item) for item in results],
        "deviations": [deviation_payload(item) for item in deviations],
        "tasks": [task_payload(item) for item in tasks],
        "reports": [report_payload(item) for item in reports],
        "attachments": [attachment_payload(item) for item in attachments],
        "signatures": [signature_payload(item) for item in signatures],
        "audit_trail": [audit_payload(item) for item in events],
    }
    record_audit(
        db,
        "inspection.consulted",
        "protocol",
        protocol.id,
        context.user.id,
        new_value={"mode": "read_only"},
        request_id=context.request_id,
        site_id=protocol.site_id,
    )
    db.commit()
    return snapshot


def dashboard_data(
    db: Session,
    context: AuthContext,
    site_id: UUID | None,
    domain: str | None,
    days: int,
    limit: int | None = 100,
) -> dict[str, Any]:
    now = utcnow()
    warning = now + timedelta(days=days)
    asset_filters = [
        Asset.deleted_at.is_(None),
        permission_scope(context, "asset.read", Asset.site_id, Asset.domain),
        *requested_scope(site_id, domain, Asset.site_id, Asset.domain),
    ]
    protocol_filters = [
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
    ]
    deviation_filters = [
        Deviation.status == DeviationStatus.OPEN,
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
    ]
    requalification_filters = [
        *asset_filters,
        Asset.qualification_due_at.is_not(None),
        Asset.qualification_due_at <= warning,
    ]
    calibration_filters = [
        *asset_filters,
        Asset.calibration_valid_until.is_not(None),
        Asset.calibration_valid_until <= warning,
    ]
    asset_count = int(db.scalar(select(func.count()).select_from(Asset).where(*asset_filters)) or 0)
    protocol_count = int(
        db.scalar(select(func.count()).select_from(Protocol).where(*protocol_filters)) or 0
    )
    deviation_count = int(
        db.scalar(
            select(func.count())
            .select_from(Deviation)
            .join(Protocol, Deviation.protocol_id == Protocol.id)
            .where(*deviation_filters)
        )
        or 0
    )
    requalification_count = int(
        db.scalar(select(func.count()).select_from(Asset).where(*requalification_filters)) or 0
    )
    calibration_count = int(
        db.scalar(select(func.count()).select_from(Asset).where(*calibration_filters)) or 0
    )
    status_rows = db.execute(
        select(Protocol.status, func.count())
        .where(*protocol_filters)
        .group_by(Protocol.status)
    ).all()
    requalification_statement = select(Asset).where(*requalification_filters).order_by(
        Asset.qualification_due_at, Asset.code
    )
    calibration_statement = select(Asset).where(*calibration_filters).order_by(
        Asset.calibration_valid_until, Asset.code
    )
    deviation_statement = (
        select(Deviation)
        .join(Protocol, Deviation.protocol_id == Protocol.id)
        .where(*deviation_filters)
        .order_by(Deviation.created_at.desc())
    )
    if limit is not None:
        requalification_statement = requalification_statement.limit(limit)
        calibration_statement = calibration_statement.limit(limit)
        deviation_statement = deviation_statement.limit(limit)
    requalification = db.scalars(requalification_statement).all()
    calibration = db.scalars(calibration_statement).all()
    deviations = db.scalars(deviation_statement).all()
    return {
        "generated_at": now.isoformat(),
        "counts": {
            "assets": asset_count,
            "protocols": protocol_count,
            "open_deviations": deviation_count,
            "requalification_due": requalification_count,
            "calibration_due": calibration_count,
            "by_status": {str(status): int(count) for status, count in status_rows},
        },
        "requalification": [asset_payload(asset) for asset in requalification],
        "calibration": [asset_payload(asset) for asset in calibration],
        "open_deviations": [deviation_payload(item) for item in deviations],
    }


@router.get("/dashboard")
def dashboard(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=30, ge=0, le=365),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    result = dashboard_data(db, context, site_id, domain, days, limit)
    record_audit(
        db,
        "dashboard.consulted",
        "dashboard",
        "all",
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
    )
    db.commit()
    return result


@router.get("/requalification")
def requalification(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=30, ge=0, le=365),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    result = dashboard_data(db, context, site_id, domain, days, limit)
    return {
        "requalification": result["requalification"],
        "calibration": result["calibration"],
        "generated_at": result["generated_at"],
    }


@router.post("/requalification/evaluate")
def evaluate_requalification(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=30, ge=0, le=365),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "notification.create")
    if site_id is not None:
        authorize(context, "notification.create", site_id, domain)
    result = dashboard_data(db, context, site_id, domain, days, limit=None)
    due_ids = {
        UUID(payload["id"])
        for kind in ("requalification", "calibration")
        for payload in result[kind]
    }
    ordered_ids = sorted(due_ids, key=str)
    assets: list[Asset] = []
    for offset in range(0, len(ordered_ids), 500):
        assets.extend(
            db.scalars(
                select(Asset).where(
                    Asset.id.in_(ordered_ids[offset : offset + 500]),
                    Asset.deleted_at.is_(None),
                )
            ).all()
        )
    by_id = {str(asset.id): asset for asset in assets}
    entries: list[tuple[Asset, str, object]] = []
    for kind in ("requalification", "calibration"):
        for payload in result[kind]:
            asset = by_id.get(payload["id"])
            if asset is None:
                continue
            due = (
                asset.qualification_due_at
                if kind == "requalification"
                else asset.calibration_valid_until
            )
            entries.append((asset, kind, due))
    created = len(notify_requalification_batch(db, entries))
    record_audit(
        db,
        "requalification.evaluated",
        "asset",
        "all",
        context.user.id,
        new_value={
            "requalification": len(result["requalification"]),
            "calibration": len(result["calibration"]),
            "notifications_created": created,
        },
        request_id=context.request_id,
        site_id=site_id,
    )
    db.commit()
    return {
        "requalification": len(result["requalification"]),
        "calibration": len(result["calibration"]),
        "notifications_created": created,
    }


@router.get("/notifications")
def list_notifications(
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    authorize_any(context, "notification.read")
    items = db.scalars(
        select(Notification)
        .where(Notification.user_id == context.user.id)
        .order_by(Notification.created_at.desc())
        .limit(200)
    ).all()
    return [notification_payload(item) for item in items]


@router.post("/notifications/{notification_id}/read")
def read_notification(
    notification_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "notification.read")
    item = db.get(Notification, notification_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    if item.user_id != context.user.id:
        raise HTTPException(status_code=403, detail="Permission denied")
    item.read_at = item.read_at or utcnow()
    record_audit(
        db,
        "notification.read",
        "notification",
        item.id,
        context.user.id,
        request_id=context.request_id,
    )
    db.commit()
    return notification_payload(item)


@router.post("/notifications/dispatch")
def dispatch_notifications(
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "notification.dispatch")
    return dispatch_pending(db, get_settings(), context)
