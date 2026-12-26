from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import ZERO_HASH, record_audit
from app.canonical import chain_hash, hash_value
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import (
    DeviceChain,
    OfflineGrant,
    OfflinePackage,
    Protocol,
    ProtocolStatus,
    SyncBatch,
    SyncEvent,
    utcnow,
)
from app.routers.common import get_protocol
from app.routers.protocols import (
    assert_instruments_valid,
    assert_results_complete,
)
from app.schemas import (
    DeviationCreate,
    ProtocolStatusChange,
    ResultInput,
    SyncEventInput,
    SyncRequest,
)
from app.security import as_utc
from app.services.execution import VersionConflict, create_deviation, create_result
from app.services.rate_limit import authenticated_rate_limit
from app.services.signing import get_signing_service
from app.services.workflow import change_status

router = APIRouter(prefix="/api/sync", tags=["synchronization"])


class SyncFailure(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        conflicts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.conflicts = conflicts or []
        super().__init__(detail)


def event_body(event: SyncEventInput) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "entity_type": event.entity_type,
        "entity_id": event.entity_id,
        "base_version": event.base_version,
        "payload": event.payload,
        "device_time": event.device_time,
        "previous_client_hash": event.previous_client_hash,
    }


def validate_package(db: Session, protocol: Protocol, context: AuthContext, device_id: str) -> None:
    package = db.scalar(
        select(OfflinePackage)
        .where(
            OfflinePackage.protocol_id == protocol.id,
            OfflinePackage.user_id == context.user.id,
            OfflinePackage.device_id == device_id,
        )
        .order_by(OfflinePackage.issued_at.desc())
        .limit(1)
    )
    if (
        package is None
        or package.revoked_at is not None
        or as_utc(package.expires_at) <= utcnow()
    ):
        raise SyncFailure(409, "offline_package_required", "A valid offline package is required")
    signer = get_signing_service()
    grant = db.scalar(
        select(OfflineGrant)
        .where(
            OfflineGrant.user_id == context.user.id,
            OfflineGrant.device_id == device_id,
        )
        .order_by(OfflineGrant.issued_at.desc())
        .limit(1)
    )
    if (
        grant is None
        or grant.revoked_at is not None
        or as_utc(grant.expires_at) <= utcnow()
        or grant.payload.get("offline_allowed") is False
        or not signer.verify_value(grant.payload, grant.signature)
    ):
        raise SyncFailure(409, "offline_grant_required", "A valid offline grant is required")
    if not signer.verify_value(package.payload, package.signature):
        raise SyncFailure(422, "offline_package_integrity", "Offline package signature is invalid")
    if package.payload["protocol"]["content_hash"] != protocol.content_hash:
        raise SyncFailure(
            409,
            "offline_package_stale",
            "Protocol changed after package download",
            [{"protocol_id": str(protocol.id), "current_version": protocol.version}],
        )


def apply_event(
    db: Session, event: SyncEventInput, batch: SyncBatch, context: AuthContext, request_id: str
) -> dict[str, str]:
    try:
        protocol_id = UUID(event.entity_id)
    except ValueError as exc:
        raise SyncFailure(422, "invalid_entity", "Invalid protocol identifier") from exc
    protocol = get_protocol(db, protocol_id)
    authorize(context, "sync.create", protocol.site_id, protocol.domain)
    validate_package(db, protocol, context, batch.device_id)
    if event.entity_type == "result":
        data = dict(event.payload)
        data["device_id"] = batch.device_id
        data["device_time"] = event.device_time
        result_input = ResultInput.model_validate(data)
        result_input.base_version = event.base_version
        result = create_result(db, protocol, result_input, context, request_id)
        return {"entity_type": "result", "server_id": str(result.id)}
    status_input: ProtocolStatusChange | None = None
    if event.entity_type == "protocol":
        status_input = ProtocolStatusChange.model_validate(event.payload)
        if status_input.target not in {
            ProtocolStatus.IN_PROGRESS,
            ProtocolStatus.SUSPENDED,
            ProtocolStatus.RESULTS_REVIEW,
        }:
            raise SyncFailure(
                403,
                "offline_approval_forbidden",
                "Approvals require an online signature",
            )
    if event.base_version != protocol.version:
        raise VersionConflict(protocol.id, protocol.version)
    if event.entity_type == "deviation":
        data = dict(event.payload)
        data["protocol_id"] = str(protocol.id)
        data["device_id"] = batch.device_id
        data["device_time"] = event.device_time
        deviation_input = DeviationCreate.model_validate(data)
        deviation = create_deviation(db, protocol, deviation_input, context, request_id)
        return {"entity_type": "deviation", "server_id": str(deviation.id)}
    if event.entity_type == "protocol":
        assert status_input is not None
        if status_input.target == ProtocolStatus.IN_PROGRESS:
            assert_instruments_valid(db, protocol)
        if status_input.target == ProtocolStatus.RESULTS_REVIEW:
            assert_results_complete(db, protocol)
        before = protocol.status
        change_status(db, protocol, status_input.target, context, status_input.reason)
        record_audit(
            db,
            "protocol.offline_status_changed",
            "protocol",
            protocol.id,
            context.user.id,
            old_value={"status": str(before)},
            new_value={"status": str(protocol.status)},
            reason=status_input.reason,
            request_id=request_id,
            device_id=batch.device_id,
            site_id=protocol.site_id,
            domain=protocol.domain,
        )
        return {"entity_type": "protocol", "server_id": str(protocol.id)}
    raise SyncFailure(422, "unsupported_event", "Unsupported event type")


def receipt(
    db: Session,
    batch: SyncBatch,
    status: str,
    accepted: list[UUID],
    failures: list[dict[str, Any]],
    device_hash: str,
    resource_map: dict[str, dict[str, str]],
) -> dict[str, Any]:
    signer = get_signing_service()
    payload = {
        "batch_id": str(batch.id),
        "status": status,
        "accepted_event_ids": [str(item) for item in accepted],
        "resource_map": resource_map,
        "failures": failures,
        "device_last_hash": device_hash,
        "server_time": utcnow().isoformat(),
        "key_id": signer.key_id(),
    }
    return {**payload, "receipt_signature": signer.sign_value(payload)}


@router.post("")
def synchronize(
    payload: SyncRequest,
    request: Request,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sync")),
) -> JSONResponse:
    if payload.device_id != context.session.device_id:
        raise HTTPException(status_code=403, detail="Device does not match authenticated session")
    request_id = getattr(request.state, "request_id", context.request_id)
    payload_hash = hash_value(payload.model_dump(mode="json"))
    existing = db.scalar(
        select(SyncBatch).where(SyncBatch.idempotency_key == payload.idempotency_key)
    )
    if existing is not None:
        if existing.user_id != context.user.id or existing.device_id != payload.device_id:
            raise HTTPException(
                status_code=403, detail="Idempotency key belongs to another user or device"
            )
        if existing.payload_hash != payload_hash:
            raise HTTPException(
                status_code=409, detail="Idempotency key reused with different payload"
            )
        response = dict(existing.response)
        response["replayed"] = True
        status_code = (
            200 if existing.status == "accepted" else 409 if existing.status == "conflict" else 422
        )
        return JSONResponse(status_code=status_code, content=response)
    batch = SyncBatch(
        idempotency_key=payload.idempotency_key,
        user_id=context.user.id,
        device_id=payload.device_id,
        payload_hash=payload_hash,
        status="processing",
        request=payload.model_dump(mode="json"),
        response={},
    )
    db.add(batch)
    db.flush()
    accepted: list[UUID] = []
    resource_map: dict[str, dict[str, str]] = {}
    failures: list[dict[str, Any]] = []
    device_hash = ZERO_HASH
    status = "accepted"
    status_code = 200
    try:
        with db.begin_nested():
            duplicate = db.scalar(
                select(SyncEvent)
                .where(SyncEvent.id.in_([event.id for event in payload.events]))
                .limit(1)
            )
            if duplicate is not None:
                raise SyncFailure(
                    409,
                    "event_replay",
                    "Event UUID already exists; retry with the original idempotency key",
                )
            chain = db.scalar(
                select(DeviceChain)
                .where(
                    DeviceChain.user_id == context.user.id,
                    DeviceChain.device_id == payload.device_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if chain is None:
                chain = DeviceChain(
                    user_id=context.user.id,
                    device_id=payload.device_id,
                    last_hash=ZERO_HASH,
                    last_event_id=None,
                )
                db.add(chain)
                db.flush()
            device_hash = chain.last_hash
            for event in payload.events:
                expected_hash = chain_hash(device_hash, event_body(event))
                if event.previous_client_hash != device_hash or event.client_hash != expected_hash:
                    raise SyncFailure(
                        422,
                        "hash_chain",
                        "Client hash chain is invalid",
                        [{"event_id": str(event.id), "expected_hash": expected_hash}],
                    )
                resource_map[str(event.id)] = apply_event(db, event, batch, context, request_id)
                db.add(
                    SyncEvent(
                        id=event.id,
                        batch_id=batch.id,
                        entity_type=event.entity_type,
                        entity_id=event.entity_id,
                        base_version=event.base_version,
                        payload=event.payload,
                        client_hash=event.client_hash,
                        previous_client_hash=event.previous_client_hash,
                        status="accepted",
                    )
                )
                accepted.append(event.id)
                device_hash = event.client_hash
                chain.last_hash = device_hash
                chain.last_event_id = event.id
    except VersionConflict as exc:
        status, status_code = "conflict", 409
        failures = [
            {
                "code": "version_conflict",
                "entity_id": str(exc.entity_id),
                "current_version": exc.current_version,
            }
        ]
        device_hash = ZERO_HASH
    except SyncFailure as exc:
        status, status_code = (
            ("conflict" if exc.status_code == 409 else "rejected"),
            exc.status_code,
        )
        failures = [{"code": exc.code, "detail": exc.detail, "conflicts": exc.conflicts}]
        device_hash = ZERO_HASH
    except HTTPException as exc:
        status, status_code = (
            ("conflict" if exc.status_code == 409 else "rejected"),
            exc.status_code,
        )
        failures = [{"code": "request_rejected", "detail": exc.detail}]
        device_hash = ZERO_HASH
    if status != "accepted":
        accepted = []
        resource_map = {}
        chain = db.scalar(
            select(DeviceChain).where(
                DeviceChain.user_id == context.user.id, DeviceChain.device_id == payload.device_id
            )
        )
        device_hash = chain.last_hash if chain else ZERO_HASH
    response = receipt(db, batch, status, accepted, failures, device_hash, resource_map)
    batch.status = status
    batch.response = response
    record_audit(
        db,
        f"sync.batch_{status}",
        "sync_batch",
        batch.id,
        context.user.id,
        new_value={"status": status, "accepted": len(accepted), "failures": failures},
        request_id=request_id,
        device_id=payload.device_id,
    )
    db.commit()
    return JSONResponse(status_code=status_code, content=response)
