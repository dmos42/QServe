import csv
import io
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.models import Asset, Protocol, Role, User, UserRole
from tests.conftest import (
    PASSWORD,
    Environment,
    create_effective_template,
    create_running_protocol,
    template_content,
)
from tests.test_cdc_operations import post_result


def test_asset_requalification_policy_is_inherited_and_explicitly_clearable(
    env: Environment,
) -> None:
    due = datetime.now(UTC) + timedelta(days=30)
    created = env.client.post(
        "/api/assets",
        json={
            "site_id": str(env.site.id),
            "asset_type": "equipment",
            "code": "POLICY-001",
            "name": "Policy equipment",
            "domain": "equipment",
            "qualification_due_at": due.isoformat(),
            "calibration_valid_until": due.isoformat(),
            "requalification_months": 6,
            "risk_class": "critical",
            "alert_thresholds": [90, 30, 7],
            "attributes": {},
        },
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    asset = created.json()
    assert asset["requalification_months"] == 6
    assert asset["risk_class"] == "critical"
    assert asset["alert_thresholds"] == [90, 30, 7]
    template = create_effective_template(env)
    protocol = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"]},
        headers=env.headers("author"),
    )
    assert protocol.status_code == 201, protocol.text
    assert protocol.json()["requalification_months"] == 6
    updated = env.client.put(
        f"/api/assets/{asset['id']}",
        json={
            "version": 1,
            "qualification_due_at": None,
            "calibration_valid_until": None,
            "requalification_months": 12,
            "risk_class": "high",
            "alert_thresholds": [180, 60, 30],
            "change_reason": "Approved policy review",
        },
        headers=env.headers("author"),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["qualification_due_at"] is None
    assert updated.json()["calibration_valid_until"] is None
    assert updated.json()["requalification_months"] == 12
    assert updated.json()["risk_class"] == "high"
    assert updated.json()["alert_thresholds"] == [180, 60, 30]
    reset = env.client.put(
        f"/api/assets/{asset['id']}",
        json={"version": 2, "alert_thresholds": None, "change_reason": "Reset policy"},
        headers=env.headers("author"),
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["alert_thresholds"] == [90, 30, 7]
    invalid = env.client.put(
        f"/api/assets/{asset['id']}",
        json={
            "version": 3,
            "alert_thresholds": [30, 30],
            "change_reason": "Invalid policy",
        },
        headers=env.headers("author"),
    )
    assert invalid.status_code == 422


def test_sequential_execution_enforces_previous_steps_and_second_operator(
    env: Environment,
) -> None:
    content = template_content()
    content["execution_order"] = "sequential"
    protocol, _ = create_running_protocol(env, content)
    protocol_id = protocol["id"]
    early = env.client.post(
        f"/api/protocols/{protocol_id}/results",
        json={"step_key": "pressure", "value": 2, "base_version": 0},
        headers=env.headers("executor"),
    )
    assert early.status_code == 409
    post_result(env, protocol_id, "temperature", 20)
    pressure = post_result(env, protocol_id, "pressure", 2)
    blocked = env.client.post(
        f"/api/protocols/{protocol_id}/results",
        json={"step_key": "visual", "value": "OK", "base_version": 0},
        headers=env.headers("executor"),
    )
    assert blocked.status_code == 409
    assert "second operator" in blocked.json()["detail"]
    verification = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": pressure["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    assert verification.status_code == 201, verification.text
    post_result(env, protocol_id, "visual", "OK")


def test_exports_apply_scope_before_keyset_pages(env: Environment) -> None:
    role = Role(
        name="export-scoped", permissions=["asset.read", "protocol.read", "search.read"]
    )
    user = User(
        username="scoped-export",
        display_name="Scoped export",
        password_hash=env.users["author"].password_hash,
        language="en",
    )
    env.db.add_all([role, user])
    env.db.flush()
    env.db.add(
        UserRole(
            user_id=user.id,
            role_id=role.id,
            site_id=env.site.id,
            domain="equipment",
        )
    )
    due = datetime.now(UTC) + timedelta(days=10)
    visible_assets = [
        Asset(
            site_id=env.site.id,
            asset_type="equipment",
            code=f"EQ-{index:04d}",
            name=f"Visible {index}",
            domain="equipment",
            qualification_due_at=due,
            alert_thresholds=[90, 30, 7],
            attributes={},
            created_by=user.id,
        )
        for index in range(501)
    ]
    hidden_asset = Asset(
        site_id=env.site.id,
        asset_type="equipment",
        code="AAA-HIDDEN-ASSET",
        name="Hidden asset",
        domain="other",
        qualification_due_at=due,
        alert_thresholds=[90, 30, 7],
        attributes={},
        created_by=user.id,
    )
    env.db.add_all([*visible_assets, hidden_asset])
    env.db.commit()
    template = create_effective_template(env)
    visible_protocols = [
        Protocol(
            code=f"PQ-{index:04d}",
            template_id=UUID(template["id"]),
            template_version=1,
            asset_id=visible_assets[0].id,
            site_id=env.site.id,
            domain="equipment",
            status="draft",
            content={},
            content_hash="1" * 64,
            created_by=user.id,
        )
        for index in range(501)
    ]
    hidden_protocol = Protocol(
        code="AAA-HIDDEN-PROTOCOL",
        template_id=UUID(template["id"]),
        template_version=1,
        asset_id=hidden_asset.id,
        site_id=env.site.id,
        domain="other",
        status="draft",
        content={},
        content_hash="2" * 64,
        created_by=user.id,
    )
    env.db.add_all([*visible_protocols, hidden_protocol])
    env.db.commit()
    env.login("scoped-export")
    listed = env.client.get(
        "/api/assets",
        params={"site_id": str(env.site.id), "limit": 500},
        headers=env.headers("scoped-export"),
    )
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 500
    assert all(item["domain"] == "equipment" for item in listed.json())
    assets = env.client.get(
        "/api/exports/assets",
        params={"site_id": str(env.site.id), "format": "csv"},
        headers=env.headers("scoped-export"),
    )
    assert assets.status_code == 200, assets.text
    assert len(list(csv.reader(io.StringIO(assets.text)))) == 502
    assert "AAA-HIDDEN-ASSET" not in assets.text
    protocols = env.client.get(
        "/api/exports/protocols",
        params={"format": "csv"},
        headers=env.headers("scoped-export"),
    )
    assert protocols.status_code == 200, protocols.text
    assert len(list(csv.reader(io.StringIO(protocols.text)))) == 502
    assert "AAA-HIDDEN-PROTOCOL" not in protocols.text
    due_export = env.client.get(
        "/api/exports/requalification",
        params={"format": "csv", "days": 30},
        headers=env.headers("scoped-export"),
    )
    assert due_export.status_code == 200, due_export.text
    due_rows = list(csv.reader(io.StringIO(due_export.text)))
    assert len(due_rows) == 502
    due_codes = [row[1] for row in due_rows[1:]]
    assert len(set(due_codes)) == 501
    assert set(due_codes) == {asset.code for asset in visible_assets}
    assert "AAA-HIDDEN-ASSET" not in due_export.text
