from copy import deepcopy
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.canonical import hash_value
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import DocumentTemplate, TemplateStatus, utcnow
from app.schemas import TemplateCreate, TemplateStatusChange, template_payload
from app.services.acceptance import validate_template_content
from app.services.rate_limit import authenticated_rate_limit
from app.services.scopes import permission_scope
from app.services.signatures import create_signature, signature_payload

router = APIRouter(prefix="/api/templates", tags=["templates"])

TRANSITIONS = {
    TemplateStatus.DRAFT: {TemplateStatus.IN_REVIEW},
    TemplateStatus.IN_REVIEW: {TemplateStatus.APPROVED, TemplateStatus.DRAFT},
    TemplateStatus.APPROVED: {TemplateStatus.EFFECTIVE, TemplateStatus.RETIRED},
    TemplateStatus.EFFECTIVE: {TemplateStatus.RETIRED},
    TemplateStatus.RETIRED: set(),
}
PERMISSIONS = {
    TemplateStatus.IN_REVIEW: "template.review.submit",
    TemplateStatus.APPROVED: "quality.template.approve",
    TemplateStatus.EFFECTIVE: "quality.template.effective",
    TemplateStatus.RETIRED: "quality.template.retire",
    TemplateStatus.DRAFT: "template.review.return",
}


def get_template(db: Session, template_id: UUID) -> DocumentTemplate:
    template = db.get(DocumentTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return template


@router.get("")
def list_templates(
    site_id: UUID | None = None,
    domain: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    statement = select(DocumentTemplate).where(
        permission_scope(
            context,
            "template.read",
            DocumentTemplate.site_id,
            DocumentTemplate.domain,
            allow_shared_global=True,
        )
    )
    if site_id is not None:
        statement = statement.where(
            (DocumentTemplate.site_id == site_id) | DocumentTemplate.site_id.is_(None)
        )
    if domain:
        statement = statement.where(DocumentTemplate.domain == domain)
    statement = statement.order_by(
        DocumentTemplate.code, DocumentTemplate.version.desc(), DocumentTemplate.id
    ).offset(offset).limit(limit)
    return [template_payload(item) for item in db.scalars(statement)]


@router.post("", status_code=201)
def create_template(
    payload: TemplateCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "template.create", payload.site_id, payload.domain)
    try:
        validate_template_content(payload.content)
    except (ValueError, SyntaxError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    content = deepcopy(payload.content)
    template = DocumentTemplate(
        code=payload.code.upper(),
        version=1,
        domain=payload.domain,
        site_id=payload.site_id,
        status=TemplateStatus.DRAFT,
        content=content,
        content_hash=hash_value(content),
        created_by=context.user.id,
    )
    db.add(template)
    db.flush()
    record_audit(
        db,
        "template.created",
        "template",
        template.id,
        context.user.id,
        new_value=template_payload(template),
        request_id=context.request_id,
        site_id=template.site_id,
        domain=template.domain,
    )
    db.commit()
    return template_payload(template)


@router.get("/{template_id}")
def get_template_route(
    template_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    template = get_template(db, template_id)
    authorize(
        context,
        "template.read",
        template.site_id,
        template.domain,
        allow_shared_global=True,
    )
    return template_payload(template)


@router.post("/{template_id}/versions", status_code=201)
def create_template_version(
    template_id: UUID,
    payload: TemplateCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    previous = get_template(db, template_id)
    authorize(context, "template.create", previous.site_id, previous.domain)
    if payload.code.upper() != previous.code:
        raise HTTPException(status_code=422, detail="Template code cannot change")
    try:
        validate_template_content(payload.content)
    except (ValueError, SyntaxError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    version = (
        db.scalar(
            select(DocumentTemplate.version)
            .where(DocumentTemplate.code == previous.code)
            .order_by(DocumentTemplate.version.desc())
            .limit(1)
        )
        or 0
    )
    content = deepcopy(payload.content)
    template = DocumentTemplate(
        code=previous.code,
        version=version + 1,
        domain=previous.domain,
        site_id=previous.site_id,
        status=TemplateStatus.DRAFT,
        content=content,
        content_hash=hash_value(content),
        created_by=context.user.id,
    )
    db.add(template)
    db.flush()
    record_audit(
        db,
        "template.version_created",
        "template",
        template.id,
        context.user.id,
        old_value=template_payload(previous),
        new_value=template_payload(template),
        reason="New controlled version",
        request_id=context.request_id,
        site_id=template.site_id,
        domain=template.domain,
    )
    db.commit()
    return template_payload(template)


@router.post("/{template_id}/status")
def change_template_status(
    template_id: UUID,
    payload: TemplateStatusChange,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    template = get_template(db, template_id)
    current = TemplateStatus(template.status)
    target = TemplateStatus(payload.target)
    if target not in TRANSITIONS[current]:
        raise HTTPException(status_code=409, detail="Invalid template transition")
    authorize(context, PERMISSIONS[target], template.site_id, template.domain)
    if (
        target in {TemplateStatus.APPROVED, TemplateStatus.EFFECTIVE, TemplateStatus.RETIRED}
        and not payload.password
    ):
        raise HTTPException(status_code=422, detail="Re-authentication is required")
    if target in {TemplateStatus.DRAFT, TemplateStatus.RETIRED} and not payload.reason:
        raise HTTPException(status_code=422, detail="A reason is required")
    before = template_payload(template)
    template.status = target
    if target == TemplateStatus.EFFECTIVE:
        template.effective_at = utcnow()
    if target == TemplateStatus.RETIRED:
        template.retired_at = utcnow()
    db.flush()
    signature = None
    if target in {TemplateStatus.APPROVED, TemplateStatus.EFFECTIVE, TemplateStatus.RETIRED}:
        meaning = {
            TemplateStatus.APPROVED: "approval",
            TemplateStatus.EFFECTIVE: "effective",
            TemplateStatus.RETIRED: "retirement",
        }[target]
        signature = create_signature(
            db,
            "template",
            template.id,
            meaning,
            context,
            payload.password or "",
            "password",
            context.request_id,
            mfa_code=payload.mfa_code,
        )
    record_audit(
        db,
        "template.status_changed",
        "template",
        template.id,
        context.user.id,
        old_value=before,
        new_value=template_payload(template),
        reason=payload.reason,
        request_id=context.request_id,
        site_id=template.site_id,
        domain=template.domain,
    )
    db.commit()
    result = template_payload(template)
    result["signature"] = signature_payload(signature) if signature else None
    return result
