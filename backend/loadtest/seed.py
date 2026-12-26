import os
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app import security
from app.audit import ZERO_HASH
from app.canonical import hash_value
from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    Asset,
    AuditChain,
    DocumentTemplate,
    Protocol,
    ProtocolStatus,
    Role,
    Site,
    TemplateStatus,
    User,
    UserRole,
    utcnow,
)


def main() -> None:
    settings = get_settings()
    password = os.environ.get("QSERVE_LOAD_PASSWORD", "")
    if settings.environment not in {"development", "testing", "load-testing"}:
        raise RuntimeError("Load data is forbidden in production")
    if os.environ.get("QSERVE_LOAD_SEED_CONFIRM") != "CREATE LOAD DATA":
        raise RuntimeError("Set QSERVE_LOAD_SEED_CONFIRM=CREATE LOAD DATA on a disposable database")
    if len(password) < 12:
        raise RuntimeError("QSERVE_LOAD_PASSWORD must contain at least 12 characters")
    content = {"instrument_policy": "block", "steps": []}
    content_hash = hash_value(content)
    now = utcnow()
    password_hash = security.hash_password(password)
    with SessionLocal() as db:
        if db.scalar(select(Site).where(Site.code == "LOAD-S0")) is not None:
            raise RuntimeError("Load data already exists; use a fresh disposable database")
        role = Role(
            id=uuid4(),
            name="load-reader",
            permissions=["asset.read", "protocol.read", "search.read", "notification.read"],
        )
        db.add(role)
        if db.get(AuditChain, 1) is None:
            db.add(AuditChain(id=1, last_hash=ZERO_HASH, last_event_id=None))
        db.commit()
        for site_index in range(4):
            site = Site(id=uuid4(), code=f"LOAD-S{site_index}", name=f"Load site {site_index}")
            users = [
                User(
                    id=uuid4(),
                    username=f"load-s{site_index}-u{user_index}",
                    display_name=f"Load user {site_index}-{user_index}",
                    password_hash=password_hash,
                    language="fr" if user_index % 2 else "en",
                )
                for user_index in range(30)
            ]
            assignments = [
                UserRole(user_id=user.id, role_id=role.id, site_id=site.id) for user in users
            ]
            template = DocumentTemplate(
                id=uuid4(),
                code=f"LOAD-IQOQ-S{site_index}",
                version=1,
                domain="equipment",
                site_id=site.id,
                status=TemplateStatus.EFFECTIVE,
                content=content,
                content_hash=content_hash,
                created_by=users[0].id,
                effective_at=now,
            )
            assets = [
                Asset(
                    id=uuid4(),
                    site_id=site.id,
                    asset_type="equipment",
                    code=f"LOAD-S{site_index}-A{asset_index:04d}",
                    name=f"Load asset {site_index}-{asset_index}",
                    domain="equipment",
                    qualification_due_at=now + timedelta(days=asset_index % 60 - 15),
                    calibration_valid_until=now + timedelta(days=asset_index % 90 - 20),
                    attributes={"load_test": True},
                    created_by=users[0].id,
                )
                for asset_index in range(500)
            ]
            protocols = [
                Protocol(
                    id=uuid4(),
                    code=f"LOAD-S{site_index}-P{protocol_index:04d}",
                    template_id=template.id,
                    template_version=1,
                    asset_id=assets[protocol_index].id,
                    site_id=site.id,
                    domain="equipment",
                    status=ProtocolStatus.IN_PROGRESS,
                    content=content,
                    content_hash=content_hash,
                    created_by=users[0].id,
                    started_at=now,
                    updated_at=now + timedelta(seconds=protocol_index),
                )
                for protocol_index in range(500)
            ]
            db.add(site)
            db.add_all([*users, *assignments])
            db.flush()
            db.add(template)
            db.add_all(assets)
            db.flush()
            db.add_all(protocols)
            db.commit()
    print("Created 4 sites, 120 users, 2000 assets and 2000 protocols")


if __name__ == "__main__":
    main()
