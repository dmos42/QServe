from __future__ import annotations

import hashlib
import smtplib
import ssl
from collections.abc import Iterable
from email.message import EmailMessage
from itertools import islice
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.config import Settings
from app.dependencies import AuthContext, user_has_permission
from app.models import Asset, Notification, Protocol, User, UserRole, utcnow
from app.security import user_can_authenticate

LocalizedText = str | dict[str, str]


def notification_payload(item: Notification) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "user_id": str(item.user_id),
        "kind": item.kind,
        "title": item.title,
        "body": item.body,
        "status": item.status,
        "dedupe_key": item.dedupe_key,
        "created_at": item.created_at.isoformat(),
        "sent_at": item.sent_at.isoformat() if item.sent_at else None,
        "read_at": item.read_at.isoformat() if item.read_at else None,
    }


def localized(value: LocalizedText, language: str) -> str:
    if isinstance(value, str):
        return value
    return value.get(language, value.get("en", next(iter(value.values()), "")))


def dedupe(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def create_notification_entry(
    db: Session,
    user: User,
    kind: str,
    title: LocalizedText,
    body: LocalizedText,
    key: str,
) -> tuple[Notification, bool]:
    dedupe_key = dedupe(f"{kind}:{key}:{user.id}")
    existing = db.scalar(select(Notification).where(Notification.dedupe_key == dedupe_key))
    if existing is not None:
        return existing, False
    item = Notification(
        user_id=user.id,
        kind=kind,
        title=localized(title, user.language),
        body=localized(body, user.language),
        dedupe_key=dedupe_key,
    )
    db.add(item)
    db.flush()
    return item, True


def create_notification(
    db: Session,
    user: User,
    kind: str,
    title: LocalizedText,
    body: LocalizedText,
    key: str,
) -> Notification:
    return create_notification_entry(db, user, kind, title, body, key)[0]


def notify_users(
    db: Session,
    permission: str,
    site_id: UUID | None,
    domain: str | None,
    kind: str,
    title: LocalizedText,
    body: LocalizedText,
    key: str,
    exclude_user_id: UUID | None = None,
) -> list[Notification]:
    users = (
        db.scalars(select(User).options(joinedload(User.roles).joinedload(UserRole.role)))
        .unique()
        .all()
    )
    result: list[Notification] = []
    for user in users:
        if user.id == exclude_user_id or not user_can_authenticate(user):
            continue
        if not user_has_permission(user, permission, site_id, domain):
            continue
        result.append(create_notification(db, user, kind, title, body, key))
    return result


def notify_protocol_status(db: Session, protocol: Protocol, actor_id: UUID) -> None:
    notify_users(
        db,
        "protocol.read",
        protocol.site_id,
        protocol.domain,
        "protocol.status",
        {"fr": "Statut de protocole mis à jour", "en": "Protocol status updated"},
        {
            "fr": f"Le protocole {protocol.code} est maintenant {protocol.status}.",
            "en": f"Protocol {protocol.code} is now {protocol.status}.",
        },
        f"protocol:{protocol.id}:{protocol.status}:{protocol.updated_at.isoformat()}",
        exclude_user_id=actor_id,
    )


def notify_requalification(
    db: Session, asset: Asset, kind: str, due_at: Any, threshold: int = 0
) -> list[Notification]:
    return notify_requalification_batch(db, [(asset, kind, due_at, threshold)])


def notify_requalification_batch(
    db: Session,
    entries: Iterable[tuple[Asset, str, Any, int]],
    batch_size: int = 50,
) -> list[Notification]:
    users = (
        db.scalars(select(User).options(joinedload(User.roles).joinedload(UserRole.role)))
        .unique()
        .all()
    )
    recipients = [user for user in users if user_can_authenticate(user)]
    created: list[Notification] = []
    iterator = iter(entries)
    while batch := list(islice(iterator, batch_size)):
        candidates: list[tuple[User, str, str, str, str]] = []
        candidate_keys: set[str] = set()
        for asset, kind, due_at, threshold in batch:
            due = due_at.isoformat() if hasattr(due_at, "isoformat") else str(due_at)
            stage = "OVERDUE" if threshold == 0 else f"J{threshold}"
            for user in recipients:
                if not user_has_permission(user, "asset.read", asset.site_id, asset.domain):
                    continue
                key = dedupe(
                    f"{kind}:asset:{asset.id}:{kind}:{due}:threshold:{threshold}:{user.id}"
                )
                if key in candidate_keys:
                    continue
                candidate_keys.add(key)
                title = localized(
                    {
                        "fr": f"Échéance de qualification ou d’étalonnage — {stage}",
                        "en": f"Qualification or calibration due date — {stage}",
                    },
                    user.language,
                )
                body = localized(
                    {
                        "fr": f"{asset.code} — {asset.name}: échéance {due} ({stage}).",
                        "en": f"{asset.code} — {asset.name}: due date {due} ({stage}).",
                    },
                    user.language,
                )
                candidates.append((user, kind, title, body, key))
        existing_keys: set[str] = set()
        keys = sorted(candidate_keys)
        for key_offset in range(0, len(keys), 500):
            rows = db.scalars(
                select(Notification.dedupe_key).where(
                    Notification.dedupe_key.is_not(None),
                    Notification.dedupe_key.in_(keys[key_offset : key_offset + 500]),
                )
            ).all()
            existing_keys.update(str(key) for key in rows if key is not None)
        for user, kind, title, body, key in candidates:
            if key in existing_keys:
                continue
            item = Notification(
                user_id=user.id,
                kind=kind,
                title=title,
                body=body,
                dedupe_key=key,
            )
            db.add(item)
            created.append(item)
            existing_keys.add(key)
        db.flush()
    return created


def send_smtp(settings: Settings, user: User, item: Notification) -> None:
    if not settings.smtp_host:
        raise RuntimeError("SMTP relay is not configured")
    if not user.email:
        raise ValueError("Recipient email is missing")
    message = EmailMessage()
    message["From"] = settings.smtp_from
    message["To"] = user.email
    message["Subject"] = item.title
    message.set_content(item.body)
    with smtplib.SMTP(
        settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds
    ) as smtp:
        if settings.smtp_use_tls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
            smtp.login(settings.smtp_username, password)
        smtp.send_message(message)


def dispatch_pending(
    db: Session, settings: Settings, context: AuthContext, limit: int = 100
) -> dict[str, Any]:
    statement = (
        select(Notification)
        .where(Notification.status == "pending")
        .order_by(Notification.created_at)
        .limit(limit)
    )
    if db.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True).execution_options(
            populate_existing=True
        )
    items = db.scalars(statement).all()
    sent = 0
    failed = 0
    errors: list[dict[str, str]] = []
    for item in items:
        user = db.get(User, item.user_id)
        try:
            if user is None:
                raise ValueError("Recipient does not exist")
            send_smtp(settings, user, item)
            item.status = "sent"
            item.sent_at = utcnow()
            sent += 1
        except (OSError, RuntimeError, ValueError, smtplib.SMTPException) as exc:
            item.status = "failed"
            failed += 1
            errors.append({"notification_id": str(item.id), "error": type(exc).__name__})
        record_audit(
            db,
            f"notification.{item.status}",
            "notification",
            item.id,
            context.user.id,
            new_value=notification_payload(item),
            request_id=context.request_id,
        )
        db.commit()
    return {"sent": sent, "failed": failed, "errors": errors}
