from copy import deepcopy
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.canonical import hash_value
from app.config import get_settings
from app.db import get_db
from app.dependencies import AuthContext, authorize, authorize_any, get_auth_context
from app.models import (
    Asset,
    DeviationStatus,
    DocumentTemplate,
    OfflinePackage,
    Protocol,
    ProtocolResult,
    ProtocolStatus,
    QualificationStatus,
    Report,
    TemplateStatus,
    WorkflowDefinition,
    utcnow,
)
from app.routers.common import add_months, get_protocol
from app.schemas import (
    ProtocolCreate,
    ProtocolStatusChange,
    ResultInput,
    asset_payload,
    protocol_payload,
    template_payload,
)
from app.security import as_utc
from app.services.acceptance import validate_template_content
from app.services.execution import create_result, latest_result, result_payload
from app.services.fields import resolve_prefill, validate_field_value
from app.services.rate_limit import authenticated_rate_limit
from app.services.scopes import permission_scope, requested_scope
from app.services.signatures import create_signature, signature_payload
from app.services.signing import get_signing_service
from app.services.workflow import change_status
from app.services.workflow_tasks import create_tasks_for_stage

router = APIRouter(prefix="/api/protocols", tags=["protocols"])


def deviation_payload(deviation: Any) -> dict[str, Any]:
    status = (
        deviation.status.value if hasattr(deviation.status, "value") else deviation.status
    )
    due_at = deviation.due_at
    return {
        "id": str(deviation.id),
        "protocol_id": str(deviation.protocol_id),
        "step_key": deviation.step_key,
        "description": deviation.description,
        "impact": deviation.impact,
        "justification": deviation.justification,
        "status": status,
        "version": deviation.version,
        "external_reference": deviation.external_reference,
        "created_by": str(deviation.created_by),
        "approved_by": str(deviation.approved_by) if deviation.approved_by else None,
        "approved_at": deviation.approved_at.isoformat() if deviation.approved_at else None,
        "rejection_reason": deviation.rejection_reason,
        "due_at": due_at.isoformat() if due_at else None,
        "is_overdue": bool(
            due_at and status == DeviationStatus.OPEN and as_utc(due_at) <= utcnow()
        ),
        "created_at": deviation.created_at.isoformat(),
        "updated_at": deviation.updated_at.isoformat(),
    }


def assert_instruments_valid(db: Session, protocol: Protocol) -> None:
    instruments = db.scalars(
        select(Asset).where(
            Asset.parent_id == protocol.asset_id,
            Asset.asset_type == "instrument",
            Asset.deleted_at.is_(None),
        )
    ).all()
    now = utcnow()
    expired = [
        item.code
        for item in instruments
        if not item.attributes.get("calibration_not_required")
        and (item.calibration_valid_until is None or as_utc(item.calibration_valid_until) <= now)
    ]
    if not expired:
        return
    policy = protocol.content.get("instrument_policy", "block")
    if policy == "block":
        raise HTTPException(
            status_code=409, detail=f"Expired or missing calibration: {', '.join(expired)}"
        )
    if policy != "warning":
        raise HTTPException(status_code=409, detail="Invalid instrument policy")
    record_audit(
        db,
        "protocol.instrument_warning",
        "protocol",
        protocol.id,
        None,
        new_value={"instruments": expired},
        request_id="",
        site_id=protocol.site_id,
        domain=protocol.domain,
        details={"policy": "warning"},
    )


def assert_results_complete(db: Session, protocol: Protocol) -> None:
    for step in protocol.content.get("steps", []):
        result = latest_result(db, protocol.id, step["key"])
        if result is None or not result.is_complete:
            raise HTTPException(status_code=409, detail=f"Step {step['key']} is incomplete")


@router.get("")
def list_protocols(
    site_id: UUID | None = None,
    domain: str | None = None,
    status: ProtocolStatus | None = None,
    asset_id: UUID | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    authorize_any(context, "protocol.read")
    statement = select(Protocol).where(
        permission_scope(context, "protocol.read", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
    )
    if status:
        statement = statement.where(Protocol.status == status)
    if asset_id:
        statement = statement.where(Protocol.asset_id == asset_id)
    statement = statement.order_by(
        Protocol.updated_at.desc(), Protocol.code, Protocol.id
    ).offset(offset).limit(limit)
    return [protocol_payload(item) for item in db.scalars(statement)]


@router.post("", status_code=201)
def create_protocol(
    payload: ProtocolCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    template = db.get(DocumentTemplate, payload.template_id)
    asset = db.get(Asset, payload.asset_id)
    if template is None or TemplateStatus(template.status) != TemplateStatus.EFFECTIVE:
        raise HTTPException(status_code=409, detail="Template is not effective")
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Asset not found")
    authorize(context, "protocol.create", asset.site_id, asset.domain)
    if template.site_id not in {None, asset.site_id} or template.domain != asset.domain:
        raise HTTPException(status_code=422, detail="Template and asset scope mismatch")
    authorize(
        context,
        "template.read",
        template.site_id,
        template.domain,
        allow_shared_global=True,
    )
    workflow = db.get(WorkflowDefinition, payload.workflow_id) if payload.workflow_id else None
    if payload.workflow_id and workflow is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    if workflow is not None:
        if workflow.status != "effective":
            raise HTTPException(status_code=409, detail="Workflow is not effective")
        if workflow.site_id not in {None, asset.site_id} or workflow.domain != asset.domain:
            raise HTTPException(status_code=422, detail="Workflow and asset scope mismatch")
        authorize(
            context,
            "workflow.read",
            workflow.site_id,
            workflow.domain,
            allow_shared_global=True,
        )
    snapshot = deepcopy(workflow.definition) if workflow is not None else None
    content = deepcopy(template.content)
    try:
        validate_template_content(content)
        prefill_values: dict[str, Any] = {}
        for step in content["steps"]:
            prefill = step.get("prefill")
            if prefill is None:
                continue
            if (
                prefill["source"] == "parent"
                and asset.parent is not None
                and asset.parent.deleted_at is not None
            ):
                raise ValueError("Prefill parent is retired")
            value = resolve_prefill(prefill, asset, asset.parent, asset.site)
            validate_field_value(step, value)
            prefill_values[step["key"]] = value
    except (KeyError, TypeError, ValueError, SyntaxError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid template or prefill: {exc}") from exc
    protocol = Protocol(
        code=payload.code or f"QS-{uuid4().hex[:12].upper()}",
        template_id=template.id,
        template_version=template.version,
        workflow_id=workflow.id if workflow is not None else None,
        workflow_snapshot=snapshot,
        workflow_hash=hash_value(snapshot) if snapshot is not None else None,
        asset_id=asset.id,
        site_id=asset.site_id,
        domain=asset.domain,
        status=ProtocolStatus.DRAFT,
        content=content,
        prefill_values=prefill_values,
        content_hash=hash_value(content),
        created_by=context.user.id,
        requalification_months=payload.requalification_months or asset.requalification_months,
    )
    db.add(protocol)
    db.flush()
    if snapshot is not None:
        try:
            create_tasks_for_stage(db, protocol, protocol.status, context)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    record_audit(
        db,
        "protocol.created",
        "protocol",
        protocol.id,
        context.user.id,
        new_value=protocol_payload(protocol),
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return protocol_payload(protocol)


@router.get("/{protocol_id}")
def get_protocol_route(
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    result = protocol_payload(protocol)
    result["asset"] = asset_payload(protocol.asset)
    result["results"] = [
        result_payload(item)
        for item in db.scalars(
            select(ProtocolResult)
            .where(ProtocolResult.protocol_id == protocol.id)
            .order_by(ProtocolResult.step_key, ProtocolResult.version)
        )
    ]
    result["deviations"] = [deviation_payload(item) for item in protocol.deviations]
    return result


@router.post("/{protocol_id}/status")
def change_protocol_status(
    protocol_id: UUID,
    payload: ProtocolStatusChange,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    before = protocol_payload(protocol)
    if payload.target == ProtocolStatus.IN_PROGRESS:
        assert_instruments_valid(db, protocol)
    if payload.target == ProtocolStatus.RESULTS_REVIEW:
        assert_results_complete(db, protocol)
    if payload.target in {ProtocolStatus.APPROVED, ProtocolStatus.CLOSED} and not payload.password:
        raise HTTPException(status_code=422, detail="Re-authentication is required")
    report_signature = None
    if payload.target == ProtocolStatus.REPORT_REVIEW:
        report = db.scalar(
            select(Report)
            .where(Report.protocol_id == protocol.id)
            .order_by(Report.version.desc())
            .limit(1)
        )
        if report is None:
            raise HTTPException(status_code=409, detail="Report is required")
    if payload.target == ProtocolStatus.CLOSED:
        report = db.scalar(
            select(Report)
            .where(Report.protocol_id == protocol.id)
            .order_by(Report.version.desc())
            .limit(1)
        )
        if report is None:
            raise HTTPException(status_code=409, detail="Report is required")
        from app.services.reports import approve_and_finalize_report

        report_signature = approve_and_finalize_report(
            db, report, context, payload.password or "", payload.mfa_code
        )
    change_status(db, protocol, payload.target, context, payload.reason)
    protocol_signature = None
    if payload.target == ProtocolStatus.APPROVED:
        protocol_signature = create_signature(
            db,
            "protocol",
            protocol.id,
            "approval",
            context,
            payload.password or "",
            "password",
            context.request_id,
            mfa_code=payload.mfa_code,
        )
    if payload.target == ProtocolStatus.CLOSED:
        protocol.asset.qualification_status = QualificationStatus.QUALIFIED
        if protocol.requalification_months and protocol.closed_at:
            protocol.asset.qualification_due_at = add_months(
                protocol.closed_at, protocol.requalification_months
            )
        protocol.asset.version += 1
    record_audit(
        db,
        "protocol.status_changed",
        "protocol",
        protocol.id,
        context.user.id,
        old_value=before,
        new_value=protocol_payload(protocol),
        reason=payload.reason,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    result = protocol_payload(protocol)
    result["protocol_signature"] = (
        signature_payload(protocol_signature) if protocol_signature else None
    )
    result["report_signature"] = signature_payload(report_signature) if report_signature else None
    return result


@router.post("/{protocol_id}/results", status_code=201)
def create_protocol_result(
    protocol_id: UUID,
    payload: ResultInput,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    result = create_result(db, protocol, payload, context, context.request_id)
    db.commit()
    return result_payload(result)


@router.get("/{protocol_id}/results")
def list_protocol_results(
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.read", protocol.site_id, protocol.domain)
    results = db.scalars(
        select(ProtocolResult)
        .where(ProtocolResult.protocol_id == protocol.id)
        .order_by(ProtocolResult.step_key, ProtocolResult.version)
    ).all()
    return [result_payload(item) for item in results]


@router.post("/{protocol_id}/offline-package", status_code=201)
def create_offline_package(
    protocol_id: UUID,
    device_id: str = Query(min_length=8, max_length=120),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "protocol.execute", protocol.site_id, protocol.domain)
    if device_id != context.session.device_id:
        raise HTTPException(status_code=403, detail="Device does not match authenticated session")
    if context.user.mfa_enabled:
        raise HTTPException(
            status_code=403, detail="Offline execution requires a validated MFA offline enrollment"
        )
    if ProtocolStatus(protocol.status) not in {
        ProtocolStatus.APPROVED,
        ProtocolStatus.IN_PROGRESS,
        ProtocolStatus.SUSPENDED,
    }:
        raise HTTPException(
            status_code=409, detail="Protocol is not available for offline execution"
        )
    settings = get_settings()
    now = utcnow()
    package = OfflinePackage(
        protocol_id=protocol.id,
        user_id=context.user.id,
        device_id=device_id,
        issued_at=now,
        expires_at=now + timedelta(hours=settings.offline_grant_hours),
        payload={},
        signature="",
    )
    db.add(package)
    db.flush()
    instruments = db.scalars(
        select(Asset).where(
            Asset.parent_id == protocol.asset_id,
            Asset.asset_type == "instrument",
            Asset.deleted_at.is_(None),
        )
    ).all()
    signer = get_signing_service()
    payload = {
        "package_id": str(package.id),
        "user_id": str(context.user.id),
        "device_id": device_id,
        "protocol": protocol_payload(protocol),
        "template": template_payload(protocol.template),
        "asset": asset_payload(protocol.asset),
        "instruments": [asset_payload(item) for item in instruments],
        "issued_at": now.isoformat(),
        "expires_at": package.expires_at.isoformat(),
        "server_time": now.isoformat(),
        "key_id": signer.key_id(),
    }
    package.payload = payload
    package.signature = signer.sign_value(payload)
    record_audit(
        db,
        "offline_package.issued",
        "offline_package",
        package.id,
        context.user.id,
        new_value={"protocol_id": str(protocol.id), "expires_at": package.expires_at.isoformat()},
        request_id=context.request_id,
        device_id=device_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return {
        "payload": payload,
        "signature": package.signature,
        "public_key": {
            "algorithm": "Ed25519",
            "key_id": signer.key_id(),
            "value": signer.public_key_base64(),
        },
        "public_keys": signer.verification_public_keys(),
    }
