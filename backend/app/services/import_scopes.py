import base64
import binascii
import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, exists, false, func, or_, select, true
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.dependencies import AuthContext
from app.models import ImportBatch, ImportBatchScope, utcnow
from app.security import as_utc


def encode_batch_cursor(batch: ImportBatch) -> str:
    payload = json.dumps(
        [as_utc(batch.created_at).isoformat(), str(batch.id)], separators=(",", ":")
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def decode_batch_cursor(value: str) -> tuple[datetime, UUID]:
    try:
        padded = value + "=" * (-len(value) % 4)
        created_at_raw, batch_id_raw = json.loads(
            base64.urlsafe_b64decode(padded).decode()
        )
        created_at = datetime.fromisoformat(created_at_raw)
        if created_at.tzinfo is None:
            raise ValueError("Naive cursor")
        return created_at, UUID(batch_id_raw)
    except (ValueError, TypeError, KeyError, binascii.Error, json.JSONDecodeError) as exc:
        raise ValueError("Invalid import cursor") from exc


def sync_batch_scopes(
    db: Session, batch_id: UUID, scopes: list[dict[str, Any]]
) -> None:
    normalized: set[tuple[UUID | None, str | None]] = set()
    for scope in scopes:
        if not isinstance(scope, dict):
            continue
        raw_site = scope.get("site_id")
        try:
            site_id = UUID(str(raw_site)) if raw_site else None
        except ValueError:
            continue
        raw_domain = scope.get("domain")
        domain = raw_domain if isinstance(raw_domain, str) and raw_domain else None
        normalized.add((site_id, domain))
    existing = db.scalars(
        select(ImportBatchScope).where(ImportBatchScope.batch_id == batch_id)
    ).all()
    for item in existing:
        db.delete(item)
    for site_id, domain in sorted(
        normalized, key=lambda item: (str(item[0]), item[1] or "")
    ):
        db.add(
            ImportBatchScope(batch_id=batch_id, site_id=site_id, domain=domain)
        )
    db.flush()


def visible_batches_condition(context: AuthContext) -> ColumnElement[bool]:
    conditions: list[ColumnElement[bool]] = []
    global_access = False
    now = utcnow()
    for assignment in context.user.roles:
        if assignment.expires_at is not None and as_utc(assignment.expires_at) <= now:
            continue
        permissions = assignment.role.permissions or []
        granted = (
            "import.read" in permissions
            or "*" in permissions
            or any(
                item.endswith(".*") and "import.read".startswith(item[:-1])
                for item in permissions
            )
        )
        if not granted:
            continue
        if assignment.site_id is None and assignment.domain is None:
            global_access = True
        site_condition = (
            true()
            if assignment.site_id is None
            else ImportBatchScope.site_id == assignment.site_id
        )
        domain_condition = (
            true()
            if assignment.domain is None
            else ImportBatchScope.domain == assignment.domain
        )
        conditions.append(and_(site_condition, domain_condition))
    allowed = or_(*conditions) if conditions else false()
    allowed_value = func.coalesce(allowed, false())
    scoped = select(ImportBatchScope.batch_id).where(allowed_value)
    has_unauthorized_scope = exists(
        select(ImportBatchScope.id).where(
            ImportBatchScope.batch_id == ImportBatch.id,
            ~allowed_value,
        )
    )
    has_scopes = exists(
        select(ImportBatchScope.id).where(
            ImportBatchScope.batch_id == ImportBatch.id
        )
    )
    return or_(
        true() if global_access else false(),
        and_(ImportBatch.id.in_(scoped), ~has_unauthorized_scope),
        and_(~has_scopes, true() if global_access else false()),
    )
