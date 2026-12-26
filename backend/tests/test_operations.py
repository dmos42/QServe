from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select

from app.audit import ZERO_HASH
from app.config import get_settings
from app.models import (
    Asset,
    AuditEvent,
    Notification,
    Protocol,
    Role,
    Signature,
    Site,
    User,
    UserRole,
)
from app.services import notifications as notification_service
from tests.conftest import (
    Environment,
    create_asset,
    create_effective_template,
    create_running_protocol,
)
from tests.test_workflows import create_protocol_with_workflow


def test_search_and_dashboard_respect_site_scope(env: Environment) -> None:
    create_asset(env, code="EQ-SEARCH")
    other_site = Site(code="LYON", name="Lyon")
    env.db.add(other_site)
    env.db.flush()
    env.db.commit()
    response = env.client.post(
        "/api/assets",
        json={
            "site_id": str(other_site.id),
            "asset_type": "equipment",
            "code": "EQ-OTHER-SITE",
            "name": "Other site equipment",
            "domain": "equipment",
            "attributes": {},
        },
        headers=env.headers("admin"),
    )
    assert response.status_code == 201, response.text
    search = env.client.get("/api/search", params={"q": "EQ-"}, headers=env.headers("author"))
    assert search.status_code == 200, search.text
    codes = {item["code"] for item in search.json()["results"]}
    assert "EQ-SEARCH" in codes
    assert "EQ-OTHER-SITE" not in codes
    dashboard = env.client.get("/api/dashboard", headers=env.headers("author"))
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()["counts"]["assets"] == 1


def test_requalification_alerts_are_deduplicated_and_readable(env: Environment) -> None:
    due = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    response = env.client.post(
        "/api/assets",
        json={
            "site_id": str(env.site.id),
            "asset_type": "equipment",
            "code": "EQ-DUE",
            "name": "Due equipment",
            "domain": "equipment",
            "qualification_due_at": due,
            "calibration_valid_until": due,
            "attributes": {},
        },
        headers=env.headers("author"),
    )
    assert response.status_code == 201, response.text
    first = env.client.post("/api/requalification/evaluate", headers=env.headers("approver"))
    assert first.status_code == 200, first.text
    assert first.json()["requalification"] == 1
    assert first.json()["notifications_created"] > 0
    second = env.client.post("/api/requalification/evaluate", headers=env.headers("approver"))
    assert second.status_code == 200
    assert second.json()["notifications_created"] == 0
    listing = env.client.get("/api/notifications", headers=env.headers("approver"))
    assert listing.status_code == 200
    item = next(item for item in listing.json() if item["kind"] == "requalification")
    read = env.client.post(f"/api/notifications/{item['id']}/read", headers=env.headers("approver"))
    assert read.status_code == 200
    assert read.json()["read_at"] is not None
    forbidden = env.client.post(
        f"/api/notifications/{item['id']}/read", headers=env.headers("author")
    )
    assert forbidden.status_code == 403


def test_inspection_snapshot_is_read_only_and_audited(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    response = env.client.get(
        f"/api/inspection/protocols/{protocol['id']}", headers=env.headers("auditor")
    )
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "read_only"
    assert response.json()["protocol"]["id"] == protocol["id"]
    assert "audit_trail" in response.json()
    mutation = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "suspended", "reason": "Not allowed"},
        headers=env.headers("auditor"),
    )
    assert mutation.status_code == 403


def test_inspection_does_not_mix_entity_types_with_identical_ids(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    rogue_signature = Signature(
        entity_type="template",
        entity_id=protocol["id"],
        entity_version=1,
        meaning="review",
        signer_id=env.users["admin"].id,
        record_hash="0" * 64,
        manifest={},
        previous_hash=ZERO_HASH,
        hash=uuid4().hex,
        detached_signature="",
        reauth_method="password",
    )
    rogue_event = AuditEvent(
        entity_type="unrelated",
        entity_id=protocol["id"],
        action="unrelated",
        previous_hash=ZERO_HASH,
        hash=uuid4().hex,
    )
    env.db.add_all([rogue_signature, rogue_event])
    env.db.commit()

    response = env.client.get(
        f"/api/inspection/protocols/{protocol['id']}", headers=env.headers("auditor")
    )
    assert response.status_code == 200, response.text
    assert str(rogue_signature.id) not in {
        item["id"] for item in response.json()["signatures"]
    }
    assert str(rogue_event.event_id) not in {
        item["event_id"] for item in response.json()["audit_trail"]
    }


def test_inspection_snapshot_contains_multi_level_traceability(env: Environment) -> None:
    protocol, tasks = create_protocol_with_workflow(env)
    response = env.client.get(
        f"/api/inspection/protocols/{protocol['id']}", headers=env.headers("auditor")
    )
    assert response.status_code == 200, response.text
    snapshot = response.json()
    assert snapshot["template"]["id"] == protocol["template_id"]
    assert snapshot["workflow"]["id"] == protocol["workflow_id"]
    assert {item["id"] for item in snapshot["tasks"]} == {
        item["id"] for item in tasks.values()
    }
    assert "workflow" in {item["entity_type"] for item in snapshot["signatures"]}


class FakeSMTP:
    messages: list[EmailMessage] = []

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def send_message(self, message: EmailMessage) -> None:
        self.messages.append(message)

    def starttls(self, *, context: Any) -> None:
        return None

    def login(self, username: str, password: str) -> None:
        return None


def test_smtp_dispatch_uses_configured_internal_relay(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    for username, user in env.users.items():
        user.email = f"{username}@example.internal"
    env.db.commit()
    create_running_protocol(env)
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.internal")
    monkeypatch.setattr(get_settings(), "smtp_from", "qserve@example.internal")
    FakeSMTP.messages = []
    monkeypatch.setattr(notification_service.smtplib, "SMTP", FakeSMTP)
    dispatched = env.client.post("/api/notifications/dispatch", headers=env.headers("admin"))
    assert dispatched.status_code == 200, dispatched.text
    assert dispatched.json()["sent"] >= 1
    assert FakeSMTP.messages
    assert all(message["To"].endswith("@example.internal") for message in FakeSMTP.messages)
    env.db.expire_all()
    assert (
        env.db.scalars(select(Notification).where(Notification.status == "sent")).first()
        is not None
    )


def test_smtp_errors_do_not_expose_internal_details(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_running_protocol(env)

    def fail_delivery(*args: Any) -> None:
        raise RuntimeError("smtp.internal secret detail")

    monkeypatch.setattr(notification_service, "send_smtp", fail_delivery)
    response = env.client.post("/api/notifications/dispatch", headers=env.headers("admin"))
    assert response.status_code == 200, response.text
    assert response.json()["failed"] >= 1
    assert response.json()["errors"]
    assert all(item["error"] == "RuntimeError" for item in response.json()["errors"])
    assert "secret detail" not in response.text


def test_dashboard_aggregates_large_volume_with_bounded_queries(env: Environment) -> None:
    due = datetime.now(UTC) - timedelta(days=1)
    future = datetime.now(UTC) + timedelta(days=365)
    env.db.add_all(
        [
            Asset(
                site_id=env.site.id,
                asset_type="equipment",
                code=f"EQ-BULK-{index:04d}",
                name=f"Bulk equipment {index}",
                domain="equipment",
                qualification_due_at=due,
                calibration_valid_until=future,
                attributes={},
                created_by=env.users["admin"].id,
            )
            for index in range(1200)
        ]
    )
    env.db.commit()
    select_count = 0

    def count_selects(*args: object) -> None:
        nonlocal select_count
        statement = str(args[2])
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    bind = env.db.get_bind()
    event.listen(bind, "before_cursor_execute", count_selects)
    try:
        response = env.client.get("/api/dashboard", headers=env.headers("author"))
    finally:
        event.remove(bind, "before_cursor_execute", count_selects)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["counts"]["assets"] == 1200
    assert payload["counts"]["requalification_due"] == 1200
    assert payload["counts"]["calibration_due"] == 0
    assert len(payload["requalification"]) == 100
    assert select_count <= 20, select_count


def test_protocol_limit_is_applied_after_security_scope(env: Environment) -> None:
    template = create_effective_template(env)
    visible_asset = create_asset(env, code="EQ-VISIBLE")
    other_asset = Asset(
        site_id=env.site.id,
        asset_type="equipment",
        code="EQ-OTHER-DOMAIN",
        name="Other domain",
        domain="other",
        attributes={},
        created_by=env.users["admin"].id,
    )
    role = Role(name="scoped-protocol", permissions=["protocol.read"])
    user = User(
        username="scoped",
        display_name="Scoped reader",
        password_hash=env.users["author"].password_hash,
        language="en",
    )
    env.db.add_all([other_asset, role, user])
    env.db.flush()
    env.db.add(
        UserRole(
            user_id=user.id,
            role_id=role.id,
            site_id=env.site.id,
            domain="equipment",
        )
    )
    now = datetime.now(UTC)
    visible = Protocol(
        code="PROTOCOL-VISIBLE",
        template_id=UUID(template["id"]),
        template_version=1,
        asset_id=UUID(visible_asset["id"]),
        site_id=env.site.id,
        domain="equipment",
        content={},
        content_hash="1" * 64,
        created_by=user.id,
        updated_at=now - timedelta(days=1),
    )
    env.db.add(visible)
    env.db.add_all(
        [
            Protocol(
                code=f"PROTOCOL-OTHER-{index:04d}",
                template_id=UUID(template["id"]),
                template_version=1,
                asset_id=other_asset.id,
                site_id=env.site.id,
                domain="other",
                content={},
                content_hash="2" * 64,
                created_by=user.id,
                updated_at=now + timedelta(minutes=index),
            )
            for index in range(500)
        ]
    )
    env.db.commit()
    response = env.client.get("/api/protocols", headers=env.headers("scoped"))
    assert response.status_code == 200, response.text
    assert [item["code"] for item in response.json()] == ["PROTOCOL-VISIBLE"]
