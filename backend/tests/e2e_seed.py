import os
from datetime import timedelta
from uuid import uuid4

from app import security
from app.audit import ZERO_HASH
from app.bootstrap import ROLE_PERMISSIONS
from app.canonical import hash_value
from app.db import Base, SessionLocal, engine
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
    Base.metadata.create_all(engine)
    password = os.environ["QSERVE_E2E_PASSWORD"]
    password_hash = security.hash_password(password)
    now = utcnow()
    content = {
        "instrument_policy": "block",
        "steps": [
            {
                "key": "temperature",
                "type": "number",
                "labels": {"fr": "Température", "en": "Temperature"},
                "acceptance": {"operator": "between", "min": 18, "max": 25},
            },
            {
                "key": "pressure",
                "type": "number",
                "labels": {"fr": "Pression", "en": "Pressure"},
                "acceptance": {"operator": "between", "min": 1, "max": 3},
                "requires_second_operator": True,
            },
            {
                "key": "visual",
                "type": "list",
                "labels": {"fr": "Contrôle visuel", "en": "Visual check"},
                "options": [
                    {"value": "OK", "labels": {"fr": "Conforme", "en": "Conformant"}},
                    {"value": "KO", "labels": {"fr": "Non conforme", "en": "Non-conformant"}},
                ],
                "acceptance": {"operator": "eq", "value": "OK"},
            },
            {
                "key": "evidence",
                "type": "attachment",
                "labels": {"fr": "Preuve jointe", "en": "Attached evidence"},
            },
        ],
    }
    with SessionLocal() as db:
        db.add(AuditChain(id=1, last_hash=ZERO_HASH, last_event_id=None))
        roles = {
            name: Role(id=uuid4(), name=name, permissions=permissions)
            for name, permissions in ROLE_PERMISSIONS.items()
        }
        site = Site(id=uuid4(), code="E2E", name="E2E site")
        db.add_all([site, *roles.values()])
        db.flush()
        users = {}
        assignments = {
            "admin": "admin",
            "executor": "executant",
            "second": "executant",
            "author": "redacteur",
            "approver": "aq",
            "reviewer": "relecteur",
            "auditor": "auditeur",
        }
        for username, role_name in assignments.items():
            user = User(
                id=uuid4(),
                username=username,
                display_name=username.title(),
                password_hash=password_hash,
                language="en",
                email=f"{username}@e2e.internal",
            )
            users[username] = user
            db.add(user)
            db.add(
                UserRole(
                    user_id=user.id,
                    role_id=roles[role_name].id,
                    site_id=None if username == "admin" else site.id,
                )
            )
        db.flush()
        asset = Asset(
            id=uuid4(),
            site_id=site.id,
            asset_type="equipment",
            code="E2E-EQ-001",
            name="E2E qualification chamber",
            domain="equipment",
            calibration_valid_until=now + timedelta(days=365),
            attributes={},
            created_by=users["admin"].id,
        )
        instrument = Asset(
            id=uuid4(),
            site_id=site.id,
            parent_id=asset.id,
            asset_type="instrument",
            code="E2E-INST-001",
            name="E2E calibrated probe",
            domain="equipment",
            calibration_valid_until=now + timedelta(days=365),
            attributes={},
            created_by=users["admin"].id,
        )
        template = DocumentTemplate(
            id=uuid4(),
            code="E2E-IQOQ-TEMPLATE",
            version=1,
            domain="equipment",
            site_id=site.id,
            status=TemplateStatus.EFFECTIVE,
            content=content,
            content_hash=hash_value(content),
            created_by=users["admin"].id,
            effective_at=now,
        )
        protocols = [
            Protocol(
                id=uuid4(),
                code=code,
                template_id=template.id,
                template_version=1,
                asset_id=asset.id,
                site_id=site.id,
                domain="equipment",
                status=ProtocolStatus.APPROVED,
                content=content,
                content_hash=hash_value(content),
                created_by=users["admin"].id,
            )
            for code in (
                "E2E-IQOQ-001",
                "E2E-IQOQ-001-chromium",
                "E2E-IQOQ-001-firefox",
                "E2E-IQOQ-001-webkit",
            )
        ]
        db.add(asset)
        db.flush()
        db.add_all([instrument, template])
        db.flush()
        db.add_all(protocols)
        db.commit()
        print(",".join(str(protocol.id) for protocol in protocols))


if __name__ == "__main__":
    main()
