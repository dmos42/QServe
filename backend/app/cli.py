from __future__ import annotations

import argparse
import json
import tempfile
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.config import get_settings
from app.db import SessionLocal
from app.dependencies import AuthContext, user_has_permission
from app.models import AuthSession, BackupRecord, User, UserRole, utcnow
from app.security import token_digest, user_can_authenticate
from app.services.backup import create_backup, file_sha256, verify_archive
from app.services.requalification import evaluate_alerts


def cli_context(db: Session, username: str, permission: str) -> AuthContext:
    user = db.scalar(
        select(User)
        .options(joinedload(User.roles).joinedload(UserRole.role))
        .where(User.username == username)
    )
    if (
        user is None
        or not user_can_authenticate(user)
        or not user_has_permission(user, permission)
    ):
        raise RuntimeError("CLI user is inactive or lacks the required permission")
    now = utcnow()
    session = AuthSession(
        id=uuid4(),
        user_id=user.id,
        device_id="cli-backup",
        access_token_hash=token_digest("cli-access-not-a-credential"),
        refresh_token_hash=token_digest("cli-refresh-not-a-credential"),
        access_expires_at=now,
        refresh_expires_at=now,
    )
    return AuthContext(user=user, session=session, request_id=str(uuid4()))


def backup_command(db: Session, kind: str) -> None:
    permission = "archive.admin" if kind == "archive" else "backup.admin"
    context = cli_context(db, get_settings().bootstrap_admin_username, permission)
    item = create_backup(db, context, kind)
    print(json.dumps({"id": str(item.id), "sha256": item.sha256, "status": item.status}))


def verify_command(db: Session, item_id: UUID) -> None:
    context = cli_context(db, get_settings().bootstrap_admin_username, "backup.read")
    item = db.get(BackupRecord, item_id)
    if item is None or item.storage_uri is None or item.status != "completed":
        raise RuntimeError("Backup content is not available")
    path = Path(item.storage_uri)
    if not path.is_file() or file_sha256(path) != item.sha256:
        raise RuntimeError("Backup integrity failure")
    settings = get_settings()
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    (settings.storage_path / "tmp").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=settings.storage_path / "tmp") as temporary:
        verify_archive(path, Path(temporary), settings)
    record_audit(
        db,
        "backup.verified",
        "backup",
        item.id,
        context.user.id,
        request_id=context.request_id,
    )
    db.commit()
    print(json.dumps({"id": str(item.id), "valid": True}))


def prune_command(db: Session, days: int) -> None:
    if days < 1:
        raise ValueError("Retention days must be positive")
    context = cli_context(db, get_settings().bootstrap_admin_username, "backup.admin")
    cutoff = utcnow() - timedelta(days=days)
    items = db.scalars(
        select(BackupRecord)
        .where(
            BackupRecord.kind == "backup",
            BackupRecord.status == "completed",
            BackupRecord.created_at < cutoff,
        )
        .order_by(BackupRecord.created_at)
        .limit(100)
    ).all()
    for item in items:
        if item.storage_uri is None:
            raise RuntimeError("Backup storage URI is missing")
        path = Path(item.storage_uri)
        if not path.is_file() or file_sha256(path) != item.sha256:
            raise RuntimeError("Backup integrity failure; pruning refused")
    for item in items:
        assert item.storage_uri is not None
        path = Path(item.storage_uri)
        path.unlink()
        item.status = "pruned"
        item.storage_uri = None
        item.details = {**item.details, "pruned_at": utcnow().isoformat()}
        record_audit(
            db,
            "backup.pruned",
            "backup",
            item.id,
            context.user.id,
            reason=f"Approved retention: {days} days",
            request_id=context.request_id,
        )
    db.commit()
    print(json.dumps({"pruned": len(items), "retain_days": days}))


def evaluate_alerts_command(
    db: Session, site_id: UUID | None, domain: str | None, days: int | None
) -> None:
    if domain is not None and not 1 <= len(domain) <= 80:
        raise ValueError("Domain must contain between 1 and 80 characters")
    if get_settings().maintenance_mode:
        raise RuntimeError("Alert evaluation is forbidden during maintenance")
    context = cli_context(
        db, get_settings().bootstrap_admin_username, "notification.create"
    )
    result = evaluate_alerts(db, context, site_id, domain, days)
    print(json.dumps(result))


def positive_days(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


def alert_days(value: str) -> int:
    parsed = int(value)
    if not 0 <= parsed <= 3650:
        raise argparse.ArgumentTypeError("must be between 0 and 3650")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qserve")
    subcommands = parser.add_subparsers(dest="command", required=True)
    backup = subcommands.add_parser("backup")
    backup.add_argument("--kind", choices=("backup", "archive"), default="backup")
    verify = subcommands.add_parser("verify")
    verify.add_argument("--id", type=UUID, required=True)
    prune = subcommands.add_parser("prune")
    prune.add_argument("--days", type=positive_days, required=True)
    alerts = subcommands.add_parser("evaluate-alerts")
    alerts.add_argument("--site-id", type=UUID)
    alerts.add_argument("--domain")
    alerts.add_argument("--days", type=alert_days)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    with SessionLocal() as db:
        if args.command == "backup":
            backup_command(db, args.kind)
        elif args.command == "verify":
            verify_command(db, args.id)
        elif args.command == "prune":
            prune_command(db, args.days)
        else:
            evaluate_alerts_command(db, args.site_id, args.domain, args.days)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
