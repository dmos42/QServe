from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import Notification, Site
from app.services import notifications as notification_service
from tests.conftest import Environment, create_asset, create_running_protocol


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
