from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.db import get_db
from app.models import AuthSession, User, UserRole
from app.security import as_utc, token_digest, user_can_authenticate, utcnow

bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: AuthSession
    request_id: str


def get_auth_context(
    request: Request,
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> AuthContext:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required"
        )
    session = db.scalar(
        select(AuthSession)
        .options(joinedload(AuthSession.user).joinedload(User.roles).joinedload(UserRole.role))
        .where(
            AuthSession.access_token_hash == token_digest(credentials.credentials),
            AuthSession.revoked_at.is_(None),
        )
    )
    if session is None or as_utc(session.access_expires_at) <= utcnow():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    if not user_can_authenticate(session.user):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account unavailable")
    request.state.user_id = str(session.user.id)
    return AuthContext(session.user, session, getattr(request.state, "request_id", ""))


def user_has_permission(
    user: User,
    permission: str,
    site_id: UUID | None = None,
    domain: str | None = None,
    at: datetime | None = None,
    allow_shared_global: bool = False,
) -> bool:
    current = at or utcnow()
    for assignment in user.roles:
        if assignment.expires_at is not None and as_utc(assignment.expires_at) <= current:
            continue
        permissions = assignment.role.permissions or []
        granted = (
            permission in permissions
            or "*" in permissions
            or any(item.endswith(".*") and permission.startswith(item[:-1]) for item in permissions)
        )
        if not granted:
            continue
        if assignment.site_id is not None and assignment.site_id != site_id:
            if not (allow_shared_global and site_id is None):
                continue
        if assignment.domain is not None and assignment.domain != domain:
            continue
        return True
    return False


def authorize_any(context: AuthContext, permission: str) -> None:
    if any(
        user_has_permission(
            context.user,
            permission,
            assignment.site_id,
            assignment.domain,
        )
        for assignment in context.user.roles
    ):
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")


def authorize(
    context: AuthContext,
    permission: str,
    site_id: UUID | None = None,
    domain: str | None = None,
    at: datetime | None = None,
    allow_shared_global: bool = False,
) -> None:
    if not user_has_permission(
        context.user, permission, site_id, domain, at, allow_shared_global
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")


def authorize_site(context: AuthContext, permission: str, site_id: UUID) -> None:
    current = utcnow()
    for assignment in context.user.roles:
        if assignment.expires_at is not None and as_utc(assignment.expires_at) <= current:
            continue
        if assignment.site_id is not None and assignment.site_id != site_id:
            continue
        permissions = assignment.role.permissions or []
        if (
            permission in permissions
            or "*" in permissions
            or any(item.endswith(".*") and permission.startswith(item[:-1]) for item in permissions)
        ):
            return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied")
