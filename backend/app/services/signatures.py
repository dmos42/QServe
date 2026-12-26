from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import ZERO_HASH, record_audit
from app.canonical import chain_hash, hash_value
from app.dependencies import AuthContext, authorize
from app.models import (
    Deviation,
    DocumentTemplate,
    Protocol,
    ProtocolResult,
    Report,
    Signature,
    WorkflowDefinition,
    WorkflowTask,
    utcnow,
)
from app.security import verify_password
from app.services.mfa import mfa_required, verify_mfa
from app.services.signing import get_signing_service

PERMISSIONS: dict[tuple[str, str], str] = {
    ("template", "review"): "template.review",
    ("template", "approval"): "quality.template.approve",
    ("template", "effective"): "quality.template.effective",
    ("template", "retirement"): "quality.template.retire",
    ("protocol", "review"): "protocol.review",
    ("protocol", "approval"): "quality.protocol.approve",
    ("protocol", "execution"): "protocol.execute",
    ("protocol", "results_review"): "protocol.results.review",
    ("deviation", "approval"): "quality.deviation.approve",
    ("deviation", "rejection"): "quality.deviation.approve",
    ("report", "review"): "report.review",
    ("report", "approval"): "quality.report.approve",
    ("result", "verification"): "protocol.execute",
    ("result", "time_review"): "quality.time.review",
    ("workflow", "approval"): "quality.workflow.approve",
    ("workflow", "effective"): "quality.workflow.effective",
    ("workflow", "retirement"): "quality.workflow.retire",
    ("task", "completion"): "task.complete",
}


def locked_record(db: Session, model: Any, entity_id: UUID, for_update: bool = True) -> Any:
    statement = select(model).where(model.id == entity_id)
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return db.scalar(statement)


def entity_record(
    db: Session, entity_type: str, entity_id: UUID, for_update: bool = False
) -> tuple[Any, int, str, UUID | None, UUID | None, str | None]:
    entity: Any
    if entity_type == "template":
        entity = locked_record(db, DocumentTemplate, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Template not found")
        record_hash = hash_value({"content_hash": entity.content_hash, "version": entity.version})
        return entity, entity.version, record_hash, entity.site_id, entity.created_by, entity.domain
    if entity_type == "protocol":
        entity = locked_record(db, Protocol, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Protocol not found")
        record_hash = hash_value(
            {
                "content_hash": entity.content_hash,
                "version": entity.version,
                "status": entity.status,
                "workflow_hash": entity.workflow_hash,
            }
        )
        return entity, entity.version, record_hash, entity.site_id, entity.created_by, entity.domain
    if entity_type == "workflow":
        entity = locked_record(db, WorkflowDefinition, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        record_hash = hash_value(
            {
                "content_hash": entity.content_hash,
                "version": entity.version,
                "status": entity.status,
            }
        )
        return entity, entity.version, record_hash, entity.site_id, entity.created_by, entity.domain
    if entity_type == "task":
        entity = locked_record(db, WorkflowTask, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Workflow task not found")
        protocol = db.get(Protocol, entity.protocol_id)
        assert protocol is not None
        record_hash = hash_value(
            {
                "task_id": str(entity.id),
                "version": entity.version,
                "status": entity.status,
                "assignee_id": str(entity.assignee_id),
            }
        )
        return (
            entity,
            entity.version,
            record_hash,
            protocol.site_id,
            entity.created_by,
            protocol.domain,
        )
    if entity_type == "result":
        entity = locked_record(db, ProtocolResult, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Result not found")
        protocol = db.get(Protocol, entity.protocol_id)
        assert protocol is not None
        record_hash = hash_value(
            {"result_id": str(entity.id), "version": entity.version, "value": entity.value}
        )
        return (
            entity,
            entity.version,
            record_hash,
            protocol.site_id,
            entity.created_by,
            protocol.domain,
        )
    if entity_type == "deviation":
        entity = locked_record(db, Deviation, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Deviation not found")
        protocol = db.get(Protocol, entity.protocol_id)
        assert protocol is not None
        record_hash = hash_value(
            {
                "description": entity.description,
                "impact": entity.impact,
                "justification": entity.justification,
                "step_key": entity.step_key,
                "status": entity.status,
                "external_reference": entity.external_reference,
                "rejection_reason": entity.rejection_reason,
                "approved_by": str(entity.approved_by) if entity.approved_by else None,
                "approved_at": entity.approved_at.isoformat() if entity.approved_at else None,
                "version": entity.version,
            }
        )
        return (
            entity,
            entity.version,
            record_hash,
            protocol.site_id,
            entity.created_by,
            protocol.domain,
        )
    if entity_type == "report":
        entity = locked_record(db, Report, entity_id, for_update)
        if entity is None:
            raise HTTPException(status_code=404, detail="Report not found")
        protocol = db.get(Protocol, entity.protocol_id)
        assert protocol is not None
        return (
            entity,
            entity.version,
            entity.manifest.get("content_hash", entity.pdf_sha256),
            protocol.site_id,
            entity.created_by,
            protocol.domain,
        )
    raise HTTPException(status_code=422, detail="Unsupported signature entity")


def create_signature(
    db: Session,
    entity_type: str,
    entity_id: UUID,
    meaning: str,
    context: AuthContext,
    password: str,
    reauth_method: str,
    request_id: str,
    result_record: Any | None = None,
    mfa_code: str | None = None,
) -> Signature:
    permission = PERMISSIONS.get((entity_type, meaning))
    if permission is None:
        raise HTTPException(status_code=422, detail="Unsupported signature meaning")
    site_id: UUID | None
    domain: str | None
    creator_id: UUID | None
    if entity_type == "result":
        if result_record is None:
            raise HTTPException(status_code=422, detail="Result record is required")
        entity = locked_record(db, ProtocolResult, entity_id)
        if entity is None:
            raise HTTPException(status_code=404, detail="Result not found")
        entity_version = entity.version
        record_hash = hash_value(
            {"result_id": str(entity.id), "version": entity.version, "value": entity.value}
        )
        protocol = db.get(Protocol, entity.protocol_id)
        assert protocol is not None
        site_id, domain, creator_id = protocol.site_id, protocol.domain, entity.created_by
    else:
        entity, entity_version, record_hash, site_id, creator_id, domain = entity_record(
            db, entity_type, entity_id, for_update=True
        )
    authorize(context, permission, site_id, domain)
    if meaning in {"approval", "effective"} and creator_id == context.user.id:
        raise HTTPException(status_code=403, detail="Creator cannot approve this record")
    if entity_type == "result" and meaning == "verification" and creator_id == context.user.id:
        raise HTTPException(status_code=403, detail="Second operator must be different")
    if (
        entity_type == "result"
        and meaning == "time_review"
        and entity.time_quality != "untrusted"
    ):
        raise HTTPException(status_code=422, detail="Result time is already trusted")
    if not verify_password(context.user.password_hash, password):
        raise HTTPException(status_code=401, detail="Re-authentication failed")
    if mfa_required(context.user, reauth_method) and not verify_mfa(context.user, mfa_code):
        raise HTTPException(status_code=401, detail="MFA re-authentication failed")
    previous = db.scalar(
        select(Signature)
        .where(Signature.entity_type == entity_type, Signature.entity_id == str(entity_id))
        .order_by(Signature.signed_at.desc())
        .limit(1)
    )
    previous_hash = previous.hash if previous else ZERO_HASH
    signer = get_signing_service()
    signature = Signature(
        id=uuid4(),
        entity_type=entity_type,
        entity_id=str(entity_id),
        entity_version=entity_version,
        meaning=meaning,
        signer_id=context.user.id,
        signed_at=utcnow(),
        record_hash=record_hash,
        manifest={},
        previous_hash=previous_hash,
        hash=ZERO_HASH,
        detached_signature="",
        reauth_method=reauth_method,
    )
    manifest = {
        "signature_id": str(signature.id),
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "entity_version": entity_version,
        "meaning": meaning,
        "signer": {
            "id": str(context.user.id),
            "name": context.user.display_name,
            "username": context.user.username,
        },
        "signed_at": signature.signed_at.isoformat(),
        "record_hash": record_hash,
        "previous_hash": previous_hash,
        "reauth_method": reauth_method,
        "key_id": signer.key_id(),
    }
    signature.manifest = manifest
    signature.hash = chain_hash(previous_hash, manifest)
    signature.detached_signature = signer.sign_value({"manifest": manifest, "hash": signature.hash})
    db.add(signature)
    db.flush()
    record_audit(
        db,
        "signature.created",
        "signature",
        signature.id,
        context.user.id,
        new_value=manifest,
        request_id=request_id,
        site_id=site_id,
        domain=domain,
        details={"entity_type": entity_type, "entity_id": str(entity_id), "meaning": meaning},
    )
    return signature


def signature_payload(signature: Signature) -> dict[str, Any]:
    return {
        "id": str(signature.id),
        "entity_type": signature.entity_type,
        "entity_id": signature.entity_id,
        "entity_version": signature.entity_version,
        "meaning": signature.meaning,
        "signer_id": str(signature.signer_id),
        "signed_at": signature.signed_at.isoformat(),
        "record_hash": signature.record_hash,
        "manifest": signature.manifest,
        "previous_hash": signature.previous_hash,
        "hash": signature.hash,
        "detached_signature": signature.detached_signature,
        "reauth_method": signature.reauth_method,
    }


def verify_signature(db: Session, signature: Signature) -> dict[str, Any]:
    signer = get_signing_service()
    manifest_valid = signature.hash == chain_hash(signature.previous_hash, signature.manifest)
    detached_valid = signer.verify_value(
        {"manifest": signature.manifest, "hash": signature.hash}, signature.detached_signature
    )
    current_valid = False
    try:
        _, version, record_hash, _, _, _ = entity_record(
            db, signature.entity_type, UUID(signature.entity_id)
        )
        current_valid = version == signature.entity_version and record_hash == signature.record_hash
    except (HTTPException, ValueError):
        current_valid = False
    return {
        "signature_id": str(signature.id),
        "manifest_valid": manifest_valid,
        "detached_valid": detached_valid,
        "current_record_signed": current_valid,
        "valid": manifest_valid and detached_valid and current_valid,
    }
