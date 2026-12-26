from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.models import ProtocolResult
from app.services.signing import get_signing_service
from tests.conftest import (
    PASSWORD,
    Environment,
    create_asset,
    create_effective_template,
    create_running_protocol,
    template_content,
)


def test_iq_oq_execution_correction_and_offline_package(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/offline-package",
        params={"device_id": "device-executor-0001"},
        headers=env.headers("executor"),
    )
    assert response.status_code == 201, response.text
    package = response.json()
    assert get_signing_service().verify_value(package["payload"], package["signature"])
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/results",
        json={
            "step_key": "temperature",
            "value": 21.5,
            "base_version": 0,
            "device_id": "device-executor-0001",
        },
        headers=env.headers("executor"),
    )
    assert response.status_code == 201, response.text
    first = response.json()
    assert first["acceptance_status"] == "conformant"
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/results",
        json={
            "step_key": "temperature",
            "value": 22,
            "base_version": 1,
            "correction_reason": "Stabilized reading",
            "device_id": "device-executor-0001",
        },
        headers=env.headers("executor"),
    )
    assert response.status_code == 201, response.text
    corrected = response.json()
    assert corrected["version"] == 2
    assert corrected["previous_result_id"] == first["id"]
    results = env.db.scalars(
        select(ProtocolResult)
        .where(ProtocolResult.step_key == "temperature")
        .order_by(ProtocolResult.version)
    ).all()
    assert len(results) == 2
    assert results[0].value["data"] == 21.5
    assert results[1].value["data"] == 22


def test_version_conflict_does_not_overwrite(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    payload = {
        "step_key": "temperature",
        "value": 20,
        "base_version": 0,
        "device_id": "device-executor-0001",
    }
    first = env.client.post(
        f"/api/protocols/{protocol['id']}/results", json=payload, headers=env.headers("executor")
    )
    assert first.status_code == 201
    conflict = env.client.post(
        f"/api/protocols/{protocol['id']}/results", json=payload, headers=env.headers("executor")
    )
    assert conflict.status_code == 409
    results = env.db.scalars(
        select(ProtocolResult).where(ProtocolResult.step_key == "temperature")
    ).all()
    assert len(results) == 1


def test_expired_instrument_blocks_execution(env: Environment) -> None:
    asset = create_asset(env)
    create_asset(
        env,
        code="INST-EXPIRED",
        parent_id=UUID(asset["id"]),
        asset_type="instrument",
        calibration_days=-1,
    )
    template = create_effective_template(env)
    response = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"]},
        headers=env.headers("author"),
    )
    protocol = response.json()
    env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_progress"},
        headers=env.headers("executor"),
    )
    assert response.status_code == 409
    assert "calibration" in response.json()["detail"]


def test_time_drift_requires_review(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    drifted = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/results",
        json={
            "step_key": "temperature",
            "value": 20,
            "base_version": 0,
            "device_id": "device-executor-0001",
            "device_time": drifted,
        },
        headers=env.headers("executor"),
    )
    assert response.status_code == 201, response.text
    assert response.json()["time_quality"] == "untrusted"
    detail = env.client.get(f"/api/protocols/{protocol['id']}", headers=env.headers("approver"))
    assert detail.json()["time_review_required"] is True


def test_creator_cannot_approve_own_template(env: Environment) -> None:
    from app.models import Role

    aq_role = env.db.scalar(select(Role).where(Role.name == "aq"))
    assert aq_role is not None
    response = env.client.post(
        "/api/admin/user-roles",
        json={
            "user_id": str(env.users["author"].id),
            "role_id": str(aq_role.id),
            "site_id": str(env.site.id),
        },
        headers=env.headers("admin"),
    )
    assert response.status_code == 201, response.text
    payload = {
        "code": "SOD-001",
        "domain": "equipment",
        "site_id": str(env.site.id),
        "content": template_content(),
    }
    created = env.client.post("/api/templates", json=payload, headers=env.headers("author"))
    assert created.status_code == 201, created.text
    template_id = created.json()["id"]
    submitted = env.client.post(
        f"/api/templates/{template_id}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    assert submitted.status_code == 200, submitted.text
    approved = env.client.post(
        f"/api/templates/{template_id}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("author"),
    )
    assert approved.status_code == 403
