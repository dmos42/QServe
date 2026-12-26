import csv
import io

from sqlalchemy import func, select

from app.audit import record_audit, verify_audit_chain
from app.models import AuditEvent, Role, Site, User, UserRole
from tests.conftest import Environment


def test_audit_keyset_and_critical_export_enforce_domain_scope(
    env: Environment,
) -> None:
    role = Role(name="audit-equipment", permissions=["audit.read"])
    user = User(
        username="audit-equipment-user",
        display_name="Equipment auditor",
        password_hash=env.users["auditor"].password_hash,
        language="en",
    )
    other_site = Site(code="OTHER-AUDIT", name="Other audit site")
    env.db.add_all([role, user, other_site])
    env.db.flush()
    env.db.add(
        UserRole(
            user_id=user.id,
            role_id=role.id,
            site_id=env.site.id,
            domain="equipment",
        )
    )
    env.db.commit()
    baseline_id = env.db.scalar(select(func.max(AuditEvent.id))) or 0
    for index in range(505):
        record_audit(
            env.db,
            "protocol.status_changed" if index < 501 else "dashboard.consulted",
            "protocol",
            f"visible-{index:04d}",
            user.id,
            site_id=env.site.id,
            domain="equipment",
            details={"index": index},
        )
    for index in range(10):
        record_audit(
            env.db,
            "protocol.status_changed",
            "protocol",
            f"hidden-domain-{index:04d}",
            user.id,
            site_id=env.site.id,
            domain="other",
        )
        record_audit(
            env.db,
            "protocol.status_changed",
            "protocol",
            f"hidden-site-{index:04d}",
            user.id,
            site_id=other_site.id,
            domain="equipment",
        )
    env.db.commit()
    env.login("audit-equipment-user")
    headers = env.headers("audit-equipment-user")

    ids: list[int] = []
    after: int | None = None
    pages = 0
    while True:
        params: dict[str, object] = {
            "site_id": str(env.site.id),
            "limit": 100,
        }
        if after is not None:
            params["after"] = after
        response = env.client.get("/api/audit/page", params=params, headers=headers)
        assert response.status_code == 200, response.text
        payload = response.json()
        pages += 1
        page_ids = [item["id"] for item in payload["events"]]
        ids.extend(page_ids)
        assert all(item["domain"] == "equipment" for item in payload["events"])
        assert all(item["id"] > baseline_id for item in payload["events"])
        if not payload["has_more"]:
            assert payload["next_after"] is None
            break
        after = int(payload["next_after"])
    assert pages == 6
    assert len(ids) == 505
    assert len(set(ids)) == 505
    assert ids == sorted(ids, reverse=True)

    critical = env.client.get(
        "/api/audit/page",
        params={"site_id": str(env.site.id), "critical": "true", "limit": 500},
        headers=headers,
    )
    assert critical.status_code == 200, critical.text
    assert critical.json()["has_more"] is True
    assert len(critical.json()["events"]) == 500

    exported = env.client.get(
        "/api/audit/export",
        params={"site_id": str(env.site.id), "critical": "true"},
        headers=headers,
    )
    assert exported.status_code == 200, exported.text
    rows = list(csv.reader(io.StringIO(exported.text)))
    assert len(rows) == 502
    assert rows[0][5] == "domain"
    entity_ids = {row[7] for row in rows[1:]}
    assert entity_ids == {f"visible-{index:04d}" for index in range(501)}
    assert all(row[5] == "equipment" for row in rows[1:])
    assert all(row[8] == "protocol.status_changed" for row in rows[1:])

    missing = env.client.get("/api/audit/export", headers=headers)
    assert missing.status_code == 422
    valid, _ = verify_audit_chain(env.db)
    assert valid
