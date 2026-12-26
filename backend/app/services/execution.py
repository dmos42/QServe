from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.dependencies import AuthContext, authorize
from app.models import Deviation, DeviationStatus, Protocol, ProtocolResult, ProtocolStatus, utcnow
from app.schemas import DeviationCreate, ResultInput
from app.security import as_utc
from app.services.acceptance import evaluate_acceptance
from app.services.concurrency import lock_protocol
from app.services.notifications import notify_users


class VersionConflict(Exception):
    def __init__(self, entity_id: UUID, current_version: int) -> None:
        self.entity_id = entity_id
        self.current_version = current_version
        super().__init__(f"Version conflict for {entity_id}: current version is {current_version}")


def latest_result(db: Session, protocol_id: UUID, step_key: str) -> ProtocolResult | None:
    return db.scalar(
        select(ProtocolResult)
        .where(ProtocolResult.protocol_id == protocol_id, ProtocolResult.step_key == step_key)
        .order_by(ProtocolResult.version.desc())
        .limit(1)
    )


def create_result(
    db: Session,
    protocol: Protocol,
    payload: ResultInput,
    context: AuthContext,
    request_id: str,
) -> ProtocolResult:
    protocol = lock_protocol(db, protocol.id)
    authorize(context, "protocol.execute", protocol.site_id, protocol.domain)
    if payload.device_id is not None and payload.device_id != context.session.device_id:
        raise HTTPException(status_code=403, detail="Device does not match authenticated session")
    if ProtocolStatus(protocol.status) != ProtocolStatus.IN_PROGRESS:
        raise HTTPException(status_code=409, detail="Protocol is not in execution")
    step = next(
        (item for item in protocol.content.get("steps", []) if item.get("key") == payload.step_key),
        None,
    )
    if step is None:
        raise HTTPException(status_code=422, detail="Unknown step")
    previous = latest_result(db, protocol.id, payload.step_key)
    current_version = previous.version if previous else 0
    if payload.base_version != current_version:
        raise VersionConflict(protocol.id, current_version)
    if previous is not None and not payload.correction_reason:
        raise HTTPException(status_code=422, detail="Correction reason is required")
    acceptance = evaluate_acceptance(step.get("acceptance"), payload.value)
    if acceptance == "error":
        raise HTTPException(status_code=422, detail="Invalid value or acceptance rule")
    settings = get_settings()
    time_quality = "server"
    if payload.device_time is not None:
        drift = abs((utcnow() - as_utc(payload.device_time)).total_seconds())
        if drift > settings.time_drift_seconds:
            time_quality = "untrusted"
            protocol.time_review_required = True
    result = ProtocolResult(
        protocol_id=protocol.id,
        step_key=payload.step_key,
        version=current_version + 1,
        value={"data": payload.value},
        acceptance_status=acceptance,
        is_complete=payload.is_complete,
        correction_reason=payload.correction_reason,
        previous_result_id=previous.id if previous else None,
        created_by=context.user.id,
        device_id=payload.device_id,
        device_time=payload.device_time,
        time_quality=time_quality,
    )
    db.add(result)
    db.flush()
    record_audit(
        db,
        "result.corrected" if previous else "result.created",
        "protocol_result",
        result.id,
        context.user.id,
        old_value=previous.value if previous else None,
        new_value=result.value,
        reason=payload.correction_reason,
        request_id=request_id,
        device_id=payload.device_id,
        site_id=protocol.site_id,
        details={
            "step_key": payload.step_key,
            "acceptance_status": acceptance,
            "time_quality": time_quality,
            "version": result.version,
        },
    )
    return result


def create_deviation(
    db: Session,
    protocol: Protocol,
    payload: DeviationCreate,
    context: AuthContext,
    request_id: str,
) -> Deviation:
    protocol = lock_protocol(db, protocol.id)
    authorize(context, "deviation.create", protocol.site_id, protocol.domain)
    if ProtocolStatus(protocol.status) not in {
        ProtocolStatus.IN_PROGRESS,
        ProtocolStatus.SUSPENDED,
        ProtocolStatus.RESULTS_REVIEW,
    }:
        raise HTTPException(status_code=409, detail="Protocol does not accept deviations")
    deviation = Deviation(
        protocol_id=protocol.id,
        step_key=payload.step_key,
        description=payload.description,
        impact=payload.impact,
        justification=payload.justification,
        external_reference=payload.external_reference,
        status=DeviationStatus.OPEN,
        created_by=context.user.id,
    )
    db.add(deviation)
    db.flush()
    notify_users(
        db,
        "quality.deviation.approve",
        protocol.site_id,
        protocol.domain,
        "deviation.review",
        {"fr": "Écart à reviewer", "en": "Deviation requiring review"},
        {
            "fr": f"Un écart est ouvert sur le protocole {protocol.code}.",
            "en": f"A deviation is open on protocol {protocol.code}.",
        },
        f"deviation:{deviation.id}",
        exclude_user_id=context.user.id,
    )
    record_audit(
        db,
        "deviation.created",
        "deviation",
        deviation.id,
        context.user.id,
        new_value={
            "description": deviation.description,
            "impact": deviation.impact,
            "justification": deviation.justification,
            "step_key": deviation.step_key,
        },
        request_id=request_id,
        device_id=payload.device_id,
        site_id=protocol.site_id,
        details={"device_time": payload.device_time.isoformat() if payload.device_time else None},
    )
    return deviation


def result_payload(result: ProtocolResult) -> dict[str, Any]:
    return {
        "id": str(result.id),
        "protocol_id": str(result.protocol_id),
        "step_key": result.step_key,
        "version": result.version,
        "value": result.value,
        "acceptance_status": result.acceptance_status,
        "is_complete": result.is_complete,
        "correction_reason": result.correction_reason,
        "previous_result_id": str(result.previous_result_id) if result.previous_result_id else None,
        "created_by": str(result.created_by),
        "device_id": result.device_id,
        "device_time": result.device_time.isoformat() if result.device_time else None,
        "time_quality": result.time_quality,
        "created_at": result.created_at.isoformat(),
    }
