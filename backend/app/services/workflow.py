from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.dependencies import AuthContext, authorize
from app.models import (
    Deviation,
    DeviationStatus,
    Protocol,
    ProtocolResult,
    ProtocolStatus,
    Signature,
)
from app.services.concurrency import lock_protocol
from app.services.notifications import notify_protocol_status
from app.services.signatures import verify_signature
from app.services.workflow_tasks import assert_stage_tasks, create_tasks_for_stage

TRANSITIONS: dict[ProtocolStatus, set[ProtocolStatus]] = {
    ProtocolStatus.DRAFT: {ProtocolStatus.IN_REVIEW, ProtocolStatus.REJECTED},
    ProtocolStatus.IN_REVIEW: {
        ProtocolStatus.APPROVED,
        ProtocolStatus.REJECTED,
        ProtocolStatus.DRAFT,
    },
    ProtocolStatus.APPROVED: {ProtocolStatus.IN_PROGRESS, ProtocolStatus.REJECTED},
    ProtocolStatus.IN_PROGRESS: {ProtocolStatus.SUSPENDED, ProtocolStatus.RESULTS_REVIEW},
    ProtocolStatus.SUSPENDED: {ProtocolStatus.IN_PROGRESS, ProtocolStatus.REJECTED},
    ProtocolStatus.RESULTS_REVIEW: {
        ProtocolStatus.REPORT_DRAFT,
        ProtocolStatus.IN_PROGRESS,
        ProtocolStatus.REJECTED,
    },
    ProtocolStatus.REPORT_DRAFT: {ProtocolStatus.REPORT_REVIEW, ProtocolStatus.RESULTS_REVIEW},
    ProtocolStatus.REPORT_REVIEW: {
        ProtocolStatus.CLOSED,
        ProtocolStatus.REPORT_DRAFT,
        ProtocolStatus.REJECTED,
    },
    ProtocolStatus.REJECTED: {ProtocolStatus.DRAFT},
    ProtocolStatus.CLOSED: set(),
}

PERMISSIONS: dict[ProtocolStatus, str] = {
    ProtocolStatus.IN_REVIEW: "protocol.review.submit",
    ProtocolStatus.APPROVED: "quality.protocol.approve",
    ProtocolStatus.IN_PROGRESS: "protocol.execute",
    ProtocolStatus.SUSPENDED: "protocol.execute",
    ProtocolStatus.RESULTS_REVIEW: "protocol.results.submit",
    ProtocolStatus.REPORT_DRAFT: "protocol.results.review",
    ProtocolStatus.REPORT_REVIEW: "report.submit",
    ProtocolStatus.CLOSED: "quality.report.approve",
    ProtocolStatus.REJECTED: "protocol.reject",
    ProtocolStatus.DRAFT: "protocol.review.return",
}


def change_status(
    db: Session,
    protocol: Protocol,
    target: ProtocolStatus,
    context: AuthContext,
    reason: str | None = None,
) -> None:
    protocol = lock_protocol(db, protocol.id)
    current = ProtocolStatus(protocol.status)
    snapshot = protocol.workflow_snapshot or {}
    if snapshot:
        allowed = snapshot.get("transitions", {}).get(current.value, [])
        if target.value not in allowed:
            raise HTTPException(
                status_code=409, detail=f"Transition {current.value} -> {target.value} forbidden"
            )
        permission = snapshot.get("permissions", {}).get(target.value, PERMISSIONS[target])
    else:
        if target not in TRANSITIONS[current]:
            raise HTTPException(
                status_code=409, detail=f"Transition {current.value} -> {target.value} forbidden"
            )
        permission = PERMISSIONS[target]
    authorize(context, permission, protocol.site_id, protocol.domain)
    assert_stage_tasks(db, protocol, current.value)
    if (
        target in {ProtocolStatus.APPROVED, ProtocolStatus.CLOSED}
        and protocol.created_by == context.user.id
    ):
        raise HTTPException(status_code=403, detail="Creator cannot approve this record")
    if target == ProtocolStatus.CLOSED:
        assert_closeable(db, protocol)
    backward = (current, target) in {
        (ProtocolStatus.IN_REVIEW, ProtocolStatus.DRAFT),
        (ProtocolStatus.SUSPENDED, ProtocolStatus.IN_PROGRESS),
        (ProtocolStatus.RESULTS_REVIEW, ProtocolStatus.IN_PROGRESS),
        (ProtocolStatus.REPORT_DRAFT, ProtocolStatus.RESULTS_REVIEW),
        (ProtocolStatus.REPORT_REVIEW, ProtocolStatus.REPORT_DRAFT),
        (ProtocolStatus.REJECTED, ProtocolStatus.DRAFT),
    }
    if (
        target in {ProtocolStatus.REJECTED, ProtocolStatus.SUSPENDED, ProtocolStatus.CLOSED}
        or backward
    ) and not (reason and reason.strip()):
        raise HTTPException(status_code=422, detail="A reason is required")
    protocol.status = target
    protocol.version += 1
    if target == ProtocolStatus.IN_PROGRESS and protocol.started_at is None:
        from app.models import utcnow

        protocol.started_at = utcnow()
    if target == ProtocolStatus.SUSPENDED:
        protocol.suspension_reason = reason
    if target == ProtocolStatus.CLOSED:
        from app.models import utcnow

        protocol.closed_at = utcnow()
    db.flush()
    try:
        create_tasks_for_stage(db, protocol, target.value, context)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.flush()
    notify_protocol_status(db, protocol, context.user.id)


def has_signature(
    db: Session, entity_type: str, entity_id: object, meaning: str
) -> Signature | None:
    signature = db.scalar(
        select(Signature)
        .where(
            Signature.entity_type == entity_type,
            Signature.entity_id == str(entity_id),
            Signature.meaning == meaning,
        )
        .order_by(Signature.signed_at.desc())
        .limit(1)
    )
    if signature is None:
        return None
    return signature if verify_signature(db, signature)["valid"] else None


def assert_closeable(db: Session, protocol: Protocol) -> None:
    open_deviation = db.scalar(
        select(Deviation.id)
        .where(Deviation.protocol_id == protocol.id, Deviation.status == DeviationStatus.OPEN)
        .limit(1)
    )
    if open_deviation is not None:
        raise HTTPException(status_code=409, detail="Open deviation prevents closure")
    steps = protocol.content.get("steps", [])
    for step in steps:
        result = db.scalar(
            select(ProtocolResult)
            .where(
                ProtocolResult.protocol_id == protocol.id, ProtocolResult.step_key == step["key"]
            )
            .order_by(ProtocolResult.version.desc())
            .limit(1)
        )
        if result is None or not result.is_complete:
            raise HTTPException(status_code=409, detail=f"Step {step['key']} is incomplete")
        if (
            result.time_quality == "untrusted"
            and has_signature(db, "result", result.id, "time_review") is None
        ):
            raise HTTPException(status_code=409, detail=f"Step {step['key']} requires time review")
        if step.get("requires_second_operator"):
            verification = has_signature(db, "result", result.id, "verification")
            if verification is None or verification.signer_id == result.created_by:
                raise HTTPException(
                    status_code=409, detail=f"Step {step['key']} requires second operator"
                )
        if result.acceptance_status == "non_conformant":
            approved = db.scalar(
                select(Deviation.id).where(
                    Deviation.protocol_id == protocol.id,
                    Deviation.step_key == step["key"],
                    Deviation.status == DeviationStatus.APPROVED,
                )
            )
            if approved is None:
                raise HTTPException(
                    status_code=409, detail=f"Step {step['key']} requires an approved deviation"
                )
