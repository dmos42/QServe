from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.canonical import chain_hash
from app.models import AuditChain, AuditEvent, ProtocolResult, Signature, SyncEvent, utcnow
from app.security import as_utc

ZERO_HASH = "0" * 64


def event_payload(event: AuditEvent) -> dict[str, Any]:
    return {
        "event_id": str(event.event_id),
        "occurred_at": as_utc(event.occurred_at).isoformat(),
        "user_id": str(event.user_id) if event.user_id else None,
        "site_id": str(event.site_id) if event.site_id else None,
        "entity_type": event.entity_type,
        "entity_id": event.entity_id,
        "action": event.action,
        "old_value": event.old_value,
        "new_value": event.new_value,
        "reason": event.reason,
        "request_id": event.request_id,
        "device_id": event.device_id,
        "details": event.details,
        "previous_hash": event.previous_hash,
    }


def record_audit(
    db: Session,
    action: str,
    entity_type: str,
    entity_id: UUID | str,
    user_id: UUID | None,
    old_value: dict[str, Any] | None = None,
    new_value: dict[str, Any] | None = None,
    reason: str | None = None,
    request_id: str | None = None,
    device_id: str | None = None,
    site_id: UUID | None = None,
    domain: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    if domain is None:
        for value in (new_value, old_value):
            candidate = value.get("domain") if isinstance(value, dict) else None
            if isinstance(candidate, str) and candidate:
                domain = candidate
                break
    audit_details = dict(details or {})
    if domain is not None:
        if not domain or len(domain) > 80:
            raise ValueError("Invalid audit domain")
        audit_details["domain"] = domain
    chain = db.scalar(
        select(AuditChain)
        .where(AuditChain.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if chain is None:
        chain = AuditChain(id=1, last_hash=ZERO_HASH, last_event_id=None)
        db.add(chain)
        db.flush()
    entry = AuditEvent(
        event_id=uuid4(),
        occurred_at=utcnow(),
        user_id=user_id,
        site_id=site_id,
        entity_type=entity_type,
        entity_id=str(entity_id),
        action=action,
        old_value=old_value,
        new_value=new_value,
        reason=reason,
        request_id=request_id,
        device_id=device_id,
        details=audit_details,
        previous_hash=chain.last_hash,
        hash=ZERO_HASH,
    )
    entry.hash = chain_hash(chain.last_hash, event_payload(entry))
    db.add(entry)
    db.flush()
    chain.last_hash = entry.hash
    chain.last_event_id = entry.id
    return entry


def verify_audit_chain(db: Session) -> tuple[bool, int]:
    previous_hash = ZERO_HASH
    count = 0
    for entry in db.scalars(select(AuditEvent).order_by(AuditEvent.id)):
        count += 1
        if entry.previous_hash != previous_hash:
            return False, count
        expected = chain_hash(previous_hash, event_payload(entry))
        if entry.hash != expected:
            return False, count
        previous_hash = entry.hash
    chain = db.scalar(select(AuditChain).where(AuditChain.id == 1))
    if chain is not None and chain.last_hash != previous_hash:
        return False, count
    return True, count


def prevent_mutation(mapper: Any, connection: Any, target: Any) -> None:
    raise RuntimeError("Immutable GxP record")


for model in (AuditEvent, ProtocolResult, Signature, SyncEvent):
    event.listen(model, "before_update", prevent_mutation)
    event.listen(model, "before_delete", prevent_mutation)
