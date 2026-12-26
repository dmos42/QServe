import csv
import io
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit, verify_audit_chain
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context
from app.models import AuditEvent, AuthSession, OfflineGrant, Role, User, UserRole, utcnow
from app.schemas import RoleCreate, UserCreate, UserRoleCreate, user_payload
from app.security import hash_password

router = APIRouter(prefix="/api", tags=["administration"])


def spreadsheet_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


@router.post("/admin/users", status_code=201)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "user.admin")
    username = payload.username.lower()
    if db.scalar(select(User.id).where(User.username == username)):
        raise HTTPException(status_code=409, detail="Username already exists")
    email = str(payload.email).lower() if payload.email else None
    if email and db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="Email already exists")
    user = User(
        username=username,
        email=email,
        display_name=payload.display_name,
        password_hash=hash_password(payload.password),
        language=payload.language,
        is_external=payload.is_external,
        expires_at=payload.expires_at,
    )
    db.add(user)
    db.flush()
    record_audit(
        db,
        "user.created",
        "user",
        user.id,
        context.user.id,
        new_value=user_payload(user),
        request_id=context.request_id,
    )
    db.commit()
    return user_payload(user)


@router.post("/admin/roles", status_code=201)
def create_role(
    payload: RoleCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "role.admin")
    role = Role(name=payload.name, permissions=payload.permissions)
    db.add(role)
    db.flush()
    record_audit(
        db,
        "role.created",
        "role",
        role.id,
        context.user.id,
        new_value={"name": role.name, "permissions": role.permissions},
        request_id=context.request_id,
    )
    db.commit()
    return {"id": str(role.id), "name": role.name, "permissions": role.permissions}


@router.post("/admin/user-roles", status_code=201)
def assign_role(
    payload: UserRoleCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "role.admin", payload.site_id, payload.domain)
    user = db.get(User, payload.user_id)
    role = db.get(Role, payload.role_id)
    if user is None or role is None:
        raise HTTPException(status_code=422, detail="Invalid user or role")
    assignment = UserRole(
        user_id=user.id,
        role_id=role.id,
        site_id=payload.site_id,
        domain=payload.domain,
        expires_at=payload.expires_at,
    )
    db.add(assignment)
    db.flush()
    record_audit(
        db,
        "user_role.assigned",
        "user_role",
        assignment.id,
        context.user.id,
        new_value={
            "user_id": str(user.id),
            "role": role.name,
            "site_id": str(payload.site_id) if payload.site_id else None,
            "domain": payload.domain,
            "expires_at": payload.expires_at.isoformat() if payload.expires_at else None,
        },
        request_id=context.request_id,
        site_id=payload.site_id,
    )
    db.commit()
    return {"id": str(assignment.id), "user_id": str(user.id), "role": role.name}


@router.post("/admin/users/{user_id}/revoke")
def revoke_user(
    user_id: UUID,
    reason: str = Query(min_length=3, max_length=1000),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "user.admin")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    user.active = False
    for session in db.scalars(
        select(AuthSession).where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
    ):
        session.revoked_at = utcnow()
    for grant in db.scalars(
        select(OfflineGrant).where(
            OfflineGrant.user_id == user.id, OfflineGrant.revoked_at.is_(None)
        )
    ):
        grant.revoked_at = utcnow()
    record_audit(
        db,
        "user.revoked",
        "user",
        user.id,
        context.user.id,
        old_value={"active": True},
        new_value={"active": False},
        reason=reason,
        request_id=context.request_id,
    )
    db.commit()
    return user_payload(user)


@router.get("/admin/access-review")
def access_review(
    db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> Response:
    authorize(context, "user.admin")
    users = db.scalars(
        select(User)
        .options(joinedload(User.roles).joinedload(UserRole.role))
        .order_by(User.username)
    ).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "username",
            "display_name",
            "active",
            "external",
            "expires_at",
            "role",
            "site_id",
            "domain",
            "role_expires_at",
        ]
    )
    for user in users:
        for assignment in user.roles:
            writer.writerow(
                [
                    spreadsheet_cell(user.username),
                    spreadsheet_cell(user.display_name),
                    user.active,
                    user.is_external,
                    user.expires_at,
                    spreadsheet_cell(assignment.role.name),
                    assignment.site_id,
                    spreadsheet_cell(assignment.domain),
                    assignment.expires_at,
                ]
            )
    record_audit(
        db,
        "access_review.exported",
        "user",
        "all",
        context.user.id,
        request_id=context.request_id,
        details={"count": len(users)},
    )
    db.commit()
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=access-review.csv"},
    )


@router.get("/audit")
def list_audit(
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    site_id: UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    authorize(context, "audit.read", site_id)
    statement = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if entity_type:
        statement = statement.where(AuditEvent.entity_type == entity_type)
    if entity_id:
        statement = statement.where(AuditEvent.entity_id == entity_id)
    if action:
        statement = statement.where(AuditEvent.action == action)
    if site_id:
        statement = statement.where(AuditEvent.site_id == site_id)
    events = db.scalars(statement).all()
    return [
        {
            "id": item.id,
            "event_id": str(item.event_id),
            "occurred_at": item.occurred_at.isoformat(),
            "user_id": str(item.user_id) if item.user_id else None,
            "site_id": str(item.site_id) if item.site_id else None,
            "entity_type": item.entity_type,
            "entity_id": item.entity_id,
            "action": item.action,
            "old_value": item.old_value,
            "new_value": item.new_value,
            "reason": item.reason,
            "device_id": item.device_id,
            "details": item.details,
            "previous_hash": item.previous_hash,
            "hash": item.hash,
        }
        for item in events
    ]


@router.get("/audit/verify")
def verify_audit(
    db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> dict[str, Any]:
    authorize(context, "quality.audit.verify")
    valid, count = verify_audit_chain(db)
    return {"valid": valid, "events": count}


@router.get("/audit/export")
def export_audit(
    entity_id: str,
    entity_type: str,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> Response:
    authorize(context, "audit.read")
    events = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.entity_type == entity_type, AuditEvent.entity_id == entity_id)
        .order_by(AuditEvent.id)
    ).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "id",
            "occurred_at",
            "user_id",
            "action",
            "old_value",
            "new_value",
            "reason",
            "previous_hash",
            "hash",
        ]
    )
    for item in events:
        writer.writerow(
            [
                item.id,
                item.occurred_at.isoformat(),
                item.user_id,
                spreadsheet_cell(item.action),
                spreadsheet_cell(item.old_value),
                spreadsheet_cell(item.new_value),
                spreadsheet_cell(item.reason),
                item.previous_hash,
                item.hash,
            ]
        )
    record_audit(
        db,
        "audit.exported",
        entity_type,
        entity_id,
        context.user.id,
        request_id=context.request_id,
        details={"count": len(events)},
    )
    db.commit()
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=audit-{entity_type}-{entity_id}.csv"
        },
    )
