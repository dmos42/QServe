import base64
import io
from datetime import timedelta
from typing import Any

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.db import get_db
from app.dependencies import AuthContext, get_auth_context
from app.models import AuthSession, OfflineGrant, User, UserRole, utcnow
from app.schemas import LoginRequest, MfaDisable, MfaEnable, MfaEnroll, RefreshRequest, user_payload
from app.security import as_utc, new_token, token_digest, user_can_authenticate, verify_password
from app.services.mfa import (
    encrypt_secret,
    issue_recovery_codes,
    mfa_state,
    new_secret,
    provisioning_uri,
    verify_mfa,
)
from app.services.rate_limit import anonymous_rate_limit, authenticated_rate_limit
from app.services.signing import SigningService, get_signing_service

router = APIRouter(prefix="/api/auth", tags=["auth"])


def issue_grant(db: Session, user: User, device_id: str, signer: SigningService) -> dict[str, Any]:
    now = utcnow()
    from app.config import get_settings

    settings = get_settings()
    grant = OfflineGrant(
        user_id=user.id,
        device_id=device_id,
        issued_at=now,
        expires_at=now + timedelta(hours=settings.offline_grant_hours),
        payload={},
        signature="",
    )
    db.add(grant)
    db.flush()
    payload = {
        "grant_id": str(grant.id),
        "user": user_payload(user),
        "device_id": device_id,
        "offline_allowed": not user.mfa_enabled,
        "issued_at": grant.issued_at.isoformat(),
        "expires_at": grant.expires_at.isoformat(),
        "server_time": now.isoformat(),
        "key_id": signer.key_id(),
    }
    grant.payload = payload
    grant.signature = signer.sign_value(payload)
    return {"payload": payload, "signature": grant.signature}


def create_session(
    db: Session, user: User, device_id: str, rotated_from: AuthSession | None = None
) -> tuple[AuthSession, str, str]:
    from app.config import get_settings

    settings = get_settings()
    access_token = new_token()
    refresh_token = new_token()
    now = utcnow()
    session = AuthSession(
        user_id=user.id,
        device_id=device_id,
        access_token_hash=token_digest(access_token),
        refresh_token_hash=token_digest(refresh_token),
        access_expires_at=now + timedelta(minutes=settings.access_token_minutes),
        refresh_expires_at=now + timedelta(days=settings.refresh_token_days),
        rotated_from=rotated_from.id if rotated_from else None,
        created_at=now,
        last_used_at=now,
    )
    db.add(session)
    return session, access_token, refresh_token


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(anonymous_rate_limit("login")),
) -> dict[str, Any]:
    from app.config import get_settings

    settings = get_settings()
    username = payload.username.strip().lower()
    user = db.scalar(select(User).where(User.username == username))
    if user is not None and user.locked_until is not None and as_utc(user.locked_until) > utcnow():
        raise HTTPException(status_code=423, detail="Account temporarily locked")
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    user_id = user.id
    password_hash = user.password_hash
    db.rollback()
    valid = verify_password(password_hash, payload.password)
    user = db.scalar(
        select(User)
        .options(joinedload(User.roles).joinedload(UserRole.role))
        .where(User.id == user_id)
    )
    valid = (
        valid
        and user is not None
        and user.password_hash == password_hash
        and user_can_authenticate(user)
    )
    if valid and user is not None and user.mfa_enabled:
        valid = verify_mfa(user, payload.mfa_code)
    if not valid:
        if user is not None:
            user.failed_login_count += 1
            if user.failed_login_count >= settings.max_login_failures:
                user.locked_until = utcnow() + timedelta(minutes=settings.login_lock_minutes)
            record_audit(
                db,
                "auth.login.failed",
                "user",
                user.id,
                user.id,
                request_id=getattr(request.state, "request_id", ""),
                device_id=payload.device_id,
            )
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid credentials")
    assert user is not None
    user.failed_login_count = 0
    user.locked_until = None
    session, access_token, refresh_token = create_session(db, user, payload.device_id)
    db.flush()
    signer = get_signing_service()
    grant = issue_grant(db, user, payload.device_id, signer)
    record_audit(
        db,
        "auth.login.succeeded",
        "user",
        user.id,
        user.id,
        request_id=getattr(request.state, "request_id", ""),
        device_id=payload.device_id,
    )
    record_audit(
        db,
        "offline_grant.issued",
        "offline_grant",
        grant["payload"]["grant_id"],
        user.id,
        new_value={"expires_at": grant["payload"]["expires_at"]},
        request_id=getattr(request.state, "request_id", ""),
        device_id=payload.device_id,
    )
    db.commit()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
        "user": user_payload(user),
        "offline_grant": grant,
        "server_time": utcnow().isoformat(),
        "public_key": {
            "algorithm": "Ed25519",
            "key_id": signer.key_id(),
            "value": signer.public_key_base64(),
        },
        "public_keys": signer.verification_public_keys(),
    }


@router.post("/refresh")
def refresh(
    payload: RefreshRequest,
    request: Request,
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(anonymous_rate_limit("refresh")),
) -> dict[str, Any]:
    session = db.scalar(
        select(AuthSession)
        .options(joinedload(AuthSession.user).joinedload(User.roles).joinedload(UserRole.role))
        .where(
            AuthSession.refresh_token_hash == token_digest(payload.refresh_token),
            AuthSession.device_id == payload.device_id,
            AuthSession.revoked_at.is_(None),
        )
    )
    if (
        session is None
        or as_utc(session.refresh_expires_at) <= utcnow()
        or not user_can_authenticate(session.user)
    ):
        raise HTTPException(status_code=401, detail="Refresh session expired")
    session.revoked_at = utcnow()
    new_session, access_token, refresh_token = create_session(
        db, session.user, payload.device_id, session
    )
    db.flush()
    for existing_grant in db.scalars(
        select(OfflineGrant).where(
            OfflineGrant.user_id == session.user.id,
            OfflineGrant.device_id == payload.device_id,
            OfflineGrant.revoked_at.is_(None),
        )
    ):
        existing_grant.revoked_at = utcnow()
    signer = get_signing_service()
    rotated_grant = issue_grant(db, session.user, payload.device_id, signer)
    record_audit(
        db,
        "auth.session.rotated",
        "auth_session",
        new_session.id,
        session.user.id,
        request_id=getattr(request.state, "request_id", ""),
        device_id=payload.device_id,
    )
    db.commit()
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": 900,
        "user": user_payload(session.user),
        "offline_grant": rotated_grant,
        "public_key": {
            "algorithm": "Ed25519",
            "key_id": signer.key_id(),
            "value": signer.public_key_base64(),
        },
        "public_keys": signer.verification_public_keys(),
    }


@router.get("/me")
def me(context: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    return user_payload(context.user)


@router.post("/logout", status_code=204)
def logout(context: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> None:
    context.session.revoked_at = utcnow()
    for grant in db.scalars(
        select(OfflineGrant).where(
            OfflineGrant.user_id == context.user.id,
            OfflineGrant.device_id == context.session.device_id,
            OfflineGrant.revoked_at.is_(None),
        )
    ):
        grant.revoked_at = utcnow()
    record_audit(
        db,
        "auth.logout",
        "auth_session",
        context.session.id,
        context.user.id,
        request_id=context.request_id,
        device_id=context.session.device_id,
    )
    db.commit()


@router.get("/mfa/status")
def mfa_status(context: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    return mfa_state(context.user)


@router.post("/mfa/enroll")
def enroll_mfa(
    payload: MfaEnroll,
    response: Response,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    if context.user.mfa_enabled:
        raise HTTPException(status_code=409, detail="MFA is already enabled")
    if not verify_password(context.user.password_hash, payload.password):
        raise HTTPException(status_code=401, detail="Re-authentication failed")
    secret = new_secret()
    context.user.mfa_secret = encrypt_secret(secret)
    context.user.mfa_enabled = False
    context.user.mfa_recovery_hashes = []
    db.flush()
    record_audit(
        db,
        "auth.mfa.enrollment_started",
        "user",
        context.user.id,
        context.user.id,
        request_id=context.request_id,
        device_id=context.session.device_id,
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    uri = provisioning_uri(context.user, secret)
    image = qrcode.make(uri)
    buffer = io.BytesIO()
    image.save(buffer)
    qr_code = base64.b64encode(buffer.getvalue()).decode()
    return {
        "otpauth_url": uri,
        "manual_secret": secret,
        "qr_code_data_uri": f"data:image/png;base64,{qr_code}",
        "status": mfa_state(context.user),
    }


@router.post("/mfa/enable")
def enable_mfa(
    payload: MfaEnable,
    response: Response,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    if context.user.mfa_enabled:
        raise HTTPException(status_code=409, detail="MFA is already enabled")
    if not verify_password(context.user.password_hash, payload.password):
        raise HTTPException(status_code=401, detail="Re-authentication failed")
    if not context.user.mfa_secret or not verify_mfa(context.user, payload.code):
        raise HTTPException(status_code=401, detail="Invalid MFA code")
    context.user.mfa_enabled = True
    recovery_codes = issue_recovery_codes(context.user)
    now = utcnow()
    for grant in db.scalars(
        select(OfflineGrant).where(
            OfflineGrant.user_id == context.user.id, OfflineGrant.revoked_at.is_(None)
        )
    ):
        grant.revoked_at = now
    for session in db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == context.user.id,
            AuthSession.id != context.session.id,
            AuthSession.revoked_at.is_(None),
        )
    ):
        session.revoked_at = now
    record_audit(
        db,
        "auth.mfa.enabled",
        "user",
        context.user.id,
        context.user.id,
        request_id=context.request_id,
        device_id=context.session.device_id,
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {**mfa_state(context.user), "recovery_codes": recovery_codes}


@router.post("/mfa/disable")
def disable_mfa(
    payload: MfaDisable,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    if not context.user.mfa_enabled:
        raise HTTPException(status_code=409, detail="MFA is not enabled")
    if not verify_password(context.user.password_hash, payload.password) or not verify_mfa(
        context.user, payload.code
    ):
        raise HTTPException(status_code=401, detail="Re-authentication failed")
    context.user.mfa_enabled = False
    context.user.mfa_secret = None
    context.user.mfa_recovery_hashes = []
    now = utcnow()
    for grant in db.scalars(
        select(OfflineGrant).where(
            OfflineGrant.user_id == context.user.id, OfflineGrant.revoked_at.is_(None)
        )
    ):
        grant.revoked_at = now
    record_audit(
        db,
        "auth.mfa.disabled",
        "user",
        context.user.id,
        context.user.id,
        request_id=context.request_id,
        device_id=context.session.device_id,
    )
    db.commit()
    return mfa_state(context.user)
