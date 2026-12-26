from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db import get_db
from app.dependencies import AuthContext, authorize, authorize_any, get_auth_context
from app.models import Deviation, DeviationStatus, Protocol, utcnow
from app.routers.common import get_protocol
from app.routers.protocols import deviation_payload
from app.schemas import DeviationCreate, DeviationReview
from app.security import as_utc
from app.services.execution import create_deviation
from app.services.rate_limit import authenticated_rate_limit
from app.services.scopes import permission_scope, requested_scope
from app.services.signatures import create_signature, signature_payload

router = APIRouter(prefix="/api/deviations", tags=["deviations"])


@router.post("", status_code=201)
def create_deviation_route(
    payload: DeviationCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, payload.protocol_id)
    deviation = create_deviation(db, protocol, payload, context, context.request_id)
    db.commit()
    return deviation_payload(deviation)


@router.get("")
def list_deviations(
    protocol_id: UUID | None = None,
    status: DeviationStatus | None = None,
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    created_by: UUID | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    overdue: bool = False,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    if (start_at is not None and start_at.tzinfo is None) or (
        end_at is not None and end_at.tzinfo is None
    ):
        raise HTTPException(status_code=422, detail="Deviation periods require a timezone")
    if start_at is not None and end_at is not None and as_utc(start_at) > as_utc(end_at):
        raise HTTPException(status_code=422, detail="Invalid deviation period")
    filters = [
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
    ]
    if protocol_id is not None:
        protocol = get_protocol(db, protocol_id)
        authorize(context, "protocol.read", protocol.site_id, protocol.domain)
        filters.append(Deviation.protocol_id == protocol.id)
    else:
        authorize_any(context, "protocol.read")
    if status is not None:
        filters.append(Deviation.status == status)
    if created_by is not None:
        filters.append(Deviation.created_by == created_by)
    if start_at is not None:
        filters.append(Deviation.created_at >= as_utc(start_at))
    if end_at is not None:
        filters.append(Deviation.created_at <= as_utc(end_at))
    if overdue:
        filters.extend(
            [
                Deviation.status == DeviationStatus.OPEN,
                Deviation.due_at.is_not(None),
                Deviation.due_at <= utcnow(),
            ]
        )
    deviations = db.scalars(
        select(Deviation)
        .join(Protocol, Deviation.protocol_id == Protocol.id)
        .where(*filters)
        .order_by(Deviation.created_at.desc(), Deviation.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return [deviation_payload(item) for item in deviations]


@router.post("/{deviation_id}/review")
def review_deviation(
    deviation_id: UUID,
    payload: DeviationReview,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    deviation = db.get(Deviation, deviation_id)
    if deviation is None:
        raise HTTPException(status_code=404, detail="Deviation not found")
    protocol = get_protocol(db, deviation.protocol_id)
    authorize(context, "quality.deviation.approve", protocol.site_id, protocol.domain)
    if DeviationStatus(deviation.status) != DeviationStatus.OPEN:
        raise HTTPException(status_code=409, detail="Deviation already reviewed")
    before = deviation_payload(deviation)
    target = DeviationStatus(payload.target)
    deviation.status = target
    deviation.rejection_reason = payload.reason if target == DeviationStatus.REJECTED else None
    deviation.approved_by = context.user.id if target == DeviationStatus.APPROVED else None
    deviation.approved_at = utcnow() if target == DeviationStatus.APPROVED else None
    deviation.version += 1
    db.flush()
    signature = create_signature(
        db,
        "deviation",
        deviation.id,
        "approval" if target == DeviationStatus.APPROVED else "rejection",
        context,
        payload.password,
        "password",
        context.request_id,
        mfa_code=payload.mfa_code,
    )
    record_audit(
        db,
        "deviation.reviewed",
        "deviation",
        deviation.id,
        context.user.id,
        old_value=before,
        new_value=deviation_payload(deviation),
        reason=payload.reason,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    result = deviation_payload(deviation)
    result["signature"] = signature_payload(signature)
    return result
