from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import Deviation, DeviationStatus, utcnow
from app.routers.common import get_protocol
from app.routers.protocols import deviation_payload
from app.schemas import DeviationCreate, DeviationReview
from app.services.execution import create_deviation
from app.services.rate_limit import authenticated_rate_limit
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
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    deviations = db.scalars(
        select(Deviation).where(Deviation.protocol_id == protocol.id).order_by(Deviation.created_at)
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
    )
    db.commit()
    result = deviation_payload(deviation)
    result["signature"] = signature_payload(signature)
    return result
