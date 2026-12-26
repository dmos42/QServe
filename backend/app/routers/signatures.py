from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import Deviation, Protocol, ProtocolResult, Signature
from app.schemas import SignatureCreate
from app.services.rate_limit import authenticated_rate_limit
from app.services.signatures import (
    create_signature,
    entity_record,
    signature_payload,
    verify_signature,
)
from app.services.signing import get_signing_service

router = APIRouter(prefix="/api", tags=["signatures"])


def signature_scope(db: Session, signature: Signature) -> tuple[UUID | None, str | None]:
    if signature.entity_type == "result":
        result = db.get(ProtocolResult, UUID(signature.entity_id))
        if result is None:
            raise HTTPException(status_code=404, detail="Result not found")
        protocol = db.get(Protocol, result.protocol_id)
        assert protocol is not None
        return protocol.site_id, protocol.domain
    if signature.entity_type == "deviation":
        deviation = db.get(Deviation, UUID(signature.entity_id))
        if deviation is None:
            raise HTTPException(status_code=404, detail="Deviation not found")
        protocol = db.get(Protocol, deviation.protocol_id)
        assert protocol is not None
        return protocol.site_id, protocol.domain
    _, _, _, site_id, _, domain = entity_record(
        db, signature.entity_type, UUID(signature.entity_id)
    )
    return site_id, domain


@router.post("/signatures", status_code=201)
def sign_record(
    payload: SignatureCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    result = None
    if payload.entity_type == "result":
        result = db.get(ProtocolResult, payload.entity_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Result not found")
    signature = create_signature(
        db,
        payload.entity_type,
        payload.entity_id,
        payload.meaning,
        context,
        payload.password,
        payload.reauth_method,
        context.request_id,
        result,
        payload.mfa_code,
    )
    db.commit()
    return signature_payload(signature)


@router.get("/signatures")
def list_signatures(
    entity_type: str,
    entity_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    _, _, _, site_id, _, domain = entity_record(db, entity_type, entity_id)
    authorize(context, "audit.read", site_id, domain)
    signatures = db.scalars(
        select(Signature)
        .where(Signature.entity_type == entity_type, Signature.entity_id == str(entity_id))
        .order_by(Signature.signed_at)
    ).all()
    return [signature_payload(item) for item in signatures]


@router.get("/signatures/{signature_id}/verify")
def verify_signature_route(
    signature_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    signature = db.get(Signature, signature_id)
    if signature is None:
        raise HTTPException(status_code=404, detail="Signature not found")
    site_id, domain = signature_scope(db, signature)
    authorize(context, "audit.read", site_id, domain)
    return verify_signature(db, signature)


@router.get("/security/public-key")
def public_key() -> dict[str, Any]:
    signer = get_signing_service()
    return {"algorithm": "Ed25519", "key_id": signer.key_id(), "value": signer.public_key_base64()}


@router.get("/security/public-keys")
def public_keys() -> dict[str, Any]:
    return {"keys": get_signing_service().verification_public_keys()}
