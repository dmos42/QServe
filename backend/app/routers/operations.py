from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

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
from app.routers.common import get_protocol
from app.routers.protocols import deviation_payload
from app.schemas import asset_payload, protocol_payload, template_payload
from app.security import as_utc
from app.services.execution import result_payload
from app.services.notifications import (
    dispatch_pending,
    notification_payload,
    notify_requalification_batch,
)
from app.services.reports import report_payload
from app.services.requalification import current_alert_threshold, iter_due_assets
from app.services.scopes import permission_scope, requested_scope
from app.services.search import search_records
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
    limit: int = Query(default=100, ge=1, le=200),
    after: str | None = Query(default=None, max_length=2048),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    try:
        result = search_records(db, context, q, site_id, domain, limit, after)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    record_audit(
        db,
        "search.executed",
        "search",
        "all",
        context.user.id,
        new_value={"query": q, "count": result["count"], "has_more": result["has_more"]},
        request_id=context.request_id,
        site_id=site_id,
        details={"domain": domain},
    )
    db.commit()
    return result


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


def duration_sql(db: Session, start: Any, end: Any) -> Any:
    if db.get_bind().dialect.name == "postgresql":
        return func.extract("EPOCH", end - start)
    return (func.julianday(end) - func.julianday(start)) * 86400.0


def tracked_filters(
    start_at: datetime | None,
    end_at: datetime | None,
    responsible_id: UUID | None,
    created_column: Any,
    responsible_column: Any,
) -> list[Any]:
    filters = []
    if start_at is not None:
        filters.append(created_column >= as_utc(start_at))
    if end_at is not None:
        filters.append(created_column <= as_utc(end_at))
    if responsible_id is not None:
        filters.append(responsible_column == responsible_id)
    return filters


def dashboard_data(
    db: Session,
    context: AuthContext,
    site_id: UUID | None,
    domain: str | None,
    days: int,
    limit: int | None = 100,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    responsible_id: UUID | None = None,
) -> dict[str, Any]:
    now = utcnow()
    warning = now + timedelta(days=days)
    asset_filters = [
        Asset.deleted_at.is_(None),
        permission_scope(context, "asset.read", Asset.site_id, Asset.domain),
        *requested_scope(site_id, domain, Asset.site_id, Asset.domain),
        *tracked_filters(start_at, end_at, responsible_id, Asset.created_at, Asset.created_by),
    ]
    protocol_filters = [
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
        *tracked_filters(
            start_at, end_at, responsible_id, Protocol.created_at, Protocol.created_by
        ),
    ]
    deviation_base_filters = [
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
        *tracked_filters(
            start_at, end_at, responsible_id, Deviation.created_at, Deviation.created_by
        ),
    ]
    deviation_filters = [*deviation_base_filters, Deviation.status == DeviationStatus.OPEN]
    task_filters = [
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
        *tracked_filters(
            start_at, end_at, responsible_id, WorkflowTask.created_at, WorkflowTask.assignee_id
        ),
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
    task_rows = db.execute(
        select(
            WorkflowTask.stage,
            func.count(),
            func.sum(case((WorkflowTask.status == "pending", 1), else_=0)),
            func.sum(
                case(
                    (
                        and_(
                            WorkflowTask.status == "pending",
                            WorkflowTask.due_at.is_not(None),
                            WorkflowTask.due_at <= now,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            func.sum(case((WorkflowTask.status == "completed", 1), else_=0)),
        )
        .join(Protocol, WorkflowTask.protocol_id == Protocol.id)
        .where(*task_filters)
        .group_by(WorkflowTask.stage)
    ).all()
    task_duration = duration_sql(db, WorkflowTask.created_at, WorkflowTask.completed_at)
    average_task_rows = db.execute(
        select(WorkflowTask.stage, func.avg(task_duration))
        .join(Protocol, WorkflowTask.protocol_id == Protocol.id)
        .where(*task_filters, WorkflowTask.completed_at.is_not(None))
        .group_by(WorkflowTask.stage)
    ).all()
    task_averages = {
        stage: float(value) if value is not None else None for stage, value in average_task_rows
    }
    task_stages = [
        {
            "stage": stage,
            "total": int(total or 0),
            "pending": int(pending or 0),
            "overdue": int(overdue or 0),
            "completed": int(completed or 0),
            "average_completion_seconds": task_averages.get(stage),
        }
        for stage, total, pending, overdue, completed in sorted(
            task_rows, key=lambda row: (-int(row[3] or 0), -int(row[2] or 0), row[0])
        )
    ]
    deviation_status_rows = db.execute(
        select(Deviation.status, func.count())
        .join(Protocol, Deviation.protocol_id == Protocol.id)
        .where(*deviation_base_filters)
        .group_by(Deviation.status)
    ).all()
    deviation_domain_rows = db.execute(
        select(Protocol.domain, Deviation.status, func.count())
        .join(Protocol, Deviation.protocol_id == Protocol.id)
        .where(*deviation_base_filters)
        .group_by(Protocol.domain, Deviation.status)
    ).all()
    deviation_status_counts = {
        str(status): int(count) for status, count in deviation_status_rows
    }
    deviation_domains: dict[str, dict[str, int]] = {}
    for domain_name, status, count in deviation_domain_rows:
        deviation_domains.setdefault(domain_name, {})[str(status)] = int(count)
    closure = func.coalesce(Deviation.approved_at, Deviation.updated_at)
    average_closure = db.scalar(
        select(func.avg(duration_sql(db, Deviation.created_at, closure)))
        .select_from(Deviation)
        .join(Protocol, Deviation.protocol_id == Protocol.id)
        .where(
            *deviation_base_filters,
            Deviation.status.in_([DeviationStatus.APPROVED, DeviationStatus.REJECTED]),
        )
    )
    overdue_open_count = int(
        db.scalar(
            select(func.count())
            .select_from(Deviation)
            .join(Protocol, Deviation.protocol_id == Protocol.id)
            .where(
                *deviation_base_filters,
                Deviation.status == DeviationStatus.OPEN,
                Deviation.due_at.is_not(None),
                Deviation.due_at <= now,
            )
        )
        or 0
    )
    return {
        "generated_at": now.isoformat(),
        "counts": {
            "assets": asset_count,
            "protocols": protocol_count,
            "open_deviations": deviation_count,
            "requalification_due": requalification_count,
            "calibration_due": calibration_count,
            "pending_tasks": sum(int(row[2] or 0) for row in task_rows),
            "overdue_tasks": sum(int(row[3] or 0) for row in task_rows),
            "closed_deviations": sum(
                count
                for status, count in deviation_status_counts.items()
                if status in {DeviationStatus.APPROVED, DeviationStatus.REJECTED}
            ),
            "overdue_deviations": overdue_open_count,
            "by_status": {str(status): int(count) for status, count in status_rows},
        },
        "requalification": [asset_payload(asset) for asset in requalification],
        "calibration": [asset_payload(asset) for asset in calibration],
        "open_deviations": [deviation_payload(item) for item in deviations],
        "task_stages": task_stages,
        "deviation_metrics": {
            "by_status": deviation_status_counts,
            "by_domain": deviation_domains,
            "average_closure_seconds": (
                float(average_closure) if average_closure is not None else None
            ),
            "overdue_open": overdue_open_count,
        },
    }


@router.get("/dashboard")
def dashboard(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=30, ge=0, le=365),
    limit: int = Query(default=100, ge=1, le=500),
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    responsible_id: UUID | None = None,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "search.read")
    if site_id is not None:
        authorize(context, "search.read", site_id, domain)
    if (start_at is not None and start_at.tzinfo is None) or (
        end_at is not None and end_at.tzinfo is None
    ):
        raise HTTPException(status_code=422, detail="Dashboard periods require a timezone")
    if start_at is not None and end_at is not None and as_utc(start_at) > as_utc(end_at):
        raise HTTPException(status_code=422, detail="Invalid dashboard period")
    result = dashboard_data(
        db,
        context,
        site_id,
        domain,
        days,
        limit,
        start_at=start_at,
        end_at=end_at,
        responsible_id=responsible_id,
    )
    record_audit(
        db,
        "dashboard.consulted",
        "dashboard",
        "all",
        context.user.id,
        request_id=context.request_id,
        site_id=site_id,
        details={
            "domain": domain,
            "start_at": start_at.isoformat() if start_at else None,
            "end_at": end_at.isoformat() if end_at else None,
            "responsible_id": str(responsible_id) if responsible_id else None,
        },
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
    days: int | None = Query(default=None, ge=0, le=3650),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "notification.create")
    if site_id is not None:
        authorize(context, "notification.create", site_id, domain)
    now = utcnow()
    counts = {"requalification": 0, "calibration": 0}
    stages: dict[str, int] = {}

    def entries() -> Iterator[tuple[Asset, str, object, int]]:
        for asset, kind, due in iter_due_assets(db, context, site_id, domain, days):
            threshold = current_alert_threshold(asset.alert_thresholds, due, now, days)
            if threshold is None:
                continue
            counts[kind] += 1
            stage = "OVERDUE" if threshold == 0 else f"J{threshold}"
            key = f"{kind}:{stage}"
            stages[key] = stages.get(key, 0) + 1
            yield asset, kind, due, threshold

    created = len(notify_requalification_batch(db, entries()))
    result = {
        **counts,
        "notifications_created": created,
        "stages": dict(sorted(stages.items())),
    }
    record_audit(
        db,
        "requalification.evaluated",
        "asset",
        "all",
        context.user.id,
        new_value=result,
        request_id=context.request_id,
        site_id=site_id,
    )
    db.commit()
    return result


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
