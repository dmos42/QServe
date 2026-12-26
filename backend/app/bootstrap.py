import os

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Role, Site, User, UserRole
from app.security import hash_password

ROLE_PERMISSIONS = {
    "admin": ["*"],
    "aq": [
        "quality.*",
        "protocol.reject",
        "protocol.review.return",
        "deviation.create",
        "attachment.create",
        "workflow.read",
        "workflow.create",
        "workflow.review.submit",
        "workflow.review.return",
        "task.complete",
        "task.delegate",
        "asset.read",
        "template.read",
        "protocol.read",
        "report.read",
        "audit.read",
        "inspection.read",
        "search.read",
        "notification.read",
        "notification.create",
        "notification.dispatch",
        "import.read",
    ],
    "redacteur": [
        "asset.read",
        "asset.create",
        "asset.update",
        "attachment.create",
        "workflow.read",
        "workflow.create",
        "workflow.review.submit",
        "workflow.review.return",
        "task.complete",
        "task.delegate",
        "template.create",
        "template.read",
        "template.review.submit",
        "protocol.create",
        "protocol.read",
        "protocol.review.submit",
        "protocol.results.submit",
        "deviation.create",
        "report.submit",
        "report.read",
        "search.read",
        "notification.read",
        "import.create",
        "import.read",
    ],
    "executant": [
        "asset.read",
        "workflow.read",
        "task.complete",
        "protocol.read",
        "protocol.execute",
        "protocol.results.submit",
        "deviation.create",
        "attachment.create",
        "sync.create",
        "report.read",
        "search.read",
        "notification.read",
    ],
    "relecteur": [
        "asset.read",
        "workflow.read",
        "task.complete",
        "template.read",
        "protocol.read",
        "protocol.results.review",
        "protocol.reject",
        "protocol.review.return",
        "deviation.create",
        "attachment.create",
        "report.read",
        "audit.read",
        "search.read",
        "notification.read",
    ],
    "auditeur": [
        "inspection.read",
        "workflow.read",
        "asset.read",
        "protocol.read",
        "report.read",
        "audit.read",
        "search.read",
        "notification.read",
    ],
}


def bootstrap() -> None:
    username = get_settings().bootstrap_admin_username.strip().lower()
    if not username:
        raise RuntimeError("QSERVE_BOOTSTRAP_ADMIN_USERNAME must not be empty")
    with SessionLocal() as db:
        if db.scalar(select(Role.id).limit(1)) is None:
            for name, permissions in ROLE_PERMISSIONS.items():
                db.add(Role(name=name, permissions=permissions))
        site = db.scalar(select(Site).where(Site.code == "DEFAULT"))
        if site is None:
            site = Site(code="DEFAULT", name="Default site")
            db.add(site)
        db.flush()
        admin = db.scalar(select(User).where(User.username == username))
        if admin is None:
            password = os.environ.get("QSERVE_BOOTSTRAP_ADMIN_PASSWORD")
            if not password:
                raise RuntimeError("QSERVE_BOOTSTRAP_ADMIN_PASSWORD is required")
            admin = User(
                username=username,
                email=os.environ.get("QSERVE_BOOTSTRAP_ADMIN_EMAIL"),
                display_name="Administrator",
                password_hash=hash_password(password),
            )
            db.add(admin)
            db.flush()
        admin_role = db.scalar(select(Role).where(Role.name == "admin"))
        assert admin_role is not None
        if not admin.roles:
            db.add(UserRole(user_id=admin.id, role_id=admin_role.id))
        db.commit()


if __name__ == "__main__":
    bootstrap()
