from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.db import get_db
from app.dependencies import AuthContext, authorize, authorize_any, get_auth_context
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
    Signature,
    utcnow,
)
from app.routers.attachments import attachment_payload
from app.routers.common import can, get_protocol
from app.routers.protocols import deviation_payload
from app.schemas import asset_payload, protocol_payload
from app.security import as_utc
from app.services.execution import result_payload
from app.services.notifications import (
    dispatch_pending,
    notification_payload,
    notify_requalification,
)
from app.services.reports import report_payload
from app.services.signatures import signature_payload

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
            Asset.deleted_at.is_(None), or_(Asset.code.ilike(pattern), Asset.name.ilike(pattern))
        )
        .order_by(Asset.code)
        .limit(100)
    ).all()
    for asset in assets:
        if site_id is not None and asset.site_id != site_id:
            continue
        if domain is not None and asset.domain != domain:
            continue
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
            )
        )
        .order_by(Protocol.updated_at.desc())
        .limit(100)
    ).all()
    for protocol in protocols:
        if site_id is not None and protocol.site_id != site_id:
            continue
        if domain is not None and protocol.domain != domain:
            continue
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
        .where(Deviation.description.ilike(pattern))
        .order_by(Deviation.created_at.desc())
        .limit(100)
    ).all()
    for deviation in deviations:
        deviation_protocol = db.get(Protocol, deviation.protocol_id)
        if deviation_protocol is None:
            continue
        if site_id is not None and deviation_protocol.site_id != site_id:
            continue
        if domain is not None and deviation_protocol.domain != domain:
            continue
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
    entity_ids = [
        str(protocol.id),
        *(str(item.id) for item in results),
        *(str(item.id) for item in deviations),
        *(str(item.id) for item in reports),
    ]
    signatures = db.scalars(
        select(Signature).where(Signature.entity_id.in_(entity_ids)).order_by(Signature.signed_at)
    ).all()
    events = db.scalars(
        select(AuditEvent).where(AuditEvent.entity_id.in_(entity_ids)).order_by(AuditEvent.id)
    ).all()
    snapshot = {
        "mode": "read_only",
        "protocol": protocol_payload(protocol),
        "asset": asset_payload(protocol.asset),
        "results": [result_payload(item) for item in results],
        "deviations": [deviation_payload(item) for item in deviations],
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
    db: Session, context: AuthContext, site_id: UUID | None, domain: str | None, days: int
) -> dict[str, Any]:
    now = utcnow()
    warning = now + timedelta(days=days)
    assets = db.scalars(select(Asset).where(Asset.deleted_at.is_(None))).all()
    visible_assets = [
        asset
        for asset in assets
        if (site_id is None or asset.site_id == site_id)
        and (domain is None or asset.domain == domain)
        and can(context, "asset.read", asset.site_id, asset.domain)
    ]
    protocols = db.scalars(select(Protocol)).all()
    visible_protocols = [
        protocol
        for protocol in protocols
        if (site_id is None or protocol.site_id == site_id)
        and (domain is None or protocol.domain == domain)
        and can(context, "protocol.read", protocol.site_id, protocol.domain)
    ]
    deviations = db.scalars(select(Deviation).where(Deviation.status == DeviationStatus.OPEN)).all()
    visible_protocol_ids = {protocol.id for protocol in visible_protocols}
    visible_deviations = []
    for deviation in deviations:
        if deviation.protocol_id in visible_protocol_ids:
            visible_deviations.append(deviation)
    status_counts: dict[str, int] = {}
    for protocol in visible_protocols:
        status_counts[str(protocol.status)] = status_counts.get(str(protocol.status), 0) + 1
    requalification = [
        asset
        for asset in visible_assets
        if asset.qualification_due_at is not None and as_utc(asset.qualification_due_at) <= warning
    ]
    calibration = [
        asset
        for asset in visible_assets
        if asset.calibration_valid_until is not None
        and as_utc(asset.calibration_valid_until) <= warning
    ]
    return {
        "generated_at": now.isoformat(),
        "counts": {
            "assets": len(visible_assets),
            "protocols": len(visible_protocols),
            "open_deviations": len(visible_deviations),
            "requalification_due": len(requalification),
            "calibration_due": len(calibration),
            "by_status": status_counts,
        },
        "requalification": [asset_payload(asset) for asset in requalification],
        "calibration": [asset_payload(asset) for asset in calibration],
        "open_deviations": [deviation_payload(item) for item in visible_deviations],
    }


@router.get("/dashboard")
def dashboard(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=30, ge=0, le=365),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    result = dashboard_data(db, context, site_id, domain, days)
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
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    result = dashboard_data(db, context, site_id, domain, days)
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
    result = dashboard_data(db, context, site_id, domain, days)
    assets = db.scalars(select(Asset).where(Asset.deleted_at.is_(None))).all()
    by_id = {str(asset.id): asset for asset in assets}
    known_ids = set(db.scalars(select(Notification.id)).all())
    created = 0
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
            notifications = notify_requalification(db, asset, kind, due)
            created += sum(1 for item in notifications if item.id not in known_ids)
            known_ids.update(item.id for item in notifications)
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
