from typing import Any
from uuid import UUID

from sqlalchemy import and_, false, or_, true
from sqlalchemy.sql.elements import ColumnElement

from app.dependencies import AuthContext
from app.models import utcnow
from app.security import as_utc


def accessible_site_scope(context: AuthContext, site_column: Any) -> ColumnElement[bool]:
    conditions: list[ColumnElement[bool]] = []
    now = utcnow()
    for assignment in context.user.roles:
        if assignment.expires_at is not None and as_utc(assignment.expires_at) <= now:
            continue
        conditions.append(
            true() if assignment.site_id is None else site_column == assignment.site_id
        )
    return or_(*conditions) if conditions else false()


def permission_scope(
    context: AuthContext,
    permission: str,
    site_column: Any,
    domain_column: Any,
    allow_shared_global: bool = False,
) -> ColumnElement[bool]:
    conditions: list[ColumnElement[bool]] = []
    now = utcnow()
    for assignment in context.user.roles:
        if assignment.expires_at is not None and as_utc(assignment.expires_at) <= now:
            continue
        permissions = assignment.role.permissions or []
        granted = (
            permission in permissions
            or "*" in permissions
            or any(item.endswith(".*") and permission.startswith(item[:-1]) for item in permissions)
        )
        if not granted:
            continue
        site_condition = (
            true()
            if assignment.site_id is None
            else or_(site_column == assignment.site_id, site_column.is_(None))
            if allow_shared_global
            else site_column == assignment.site_id
        )
        domain_condition = (
            true() if assignment.domain is None else domain_column == assignment.domain
        )
        conditions.append(and_(site_condition, domain_condition))
    return or_(*conditions) if conditions else false()


def requested_scope(
    site_id: UUID | None,
    domain: str | None,
    site_column: Any,
    domain_column: Any,
) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = []
    if site_id is not None:
        filters.append(site_column == site_id)
    if domain is not None:
        filters.append(domain_column == domain)
    return filters
