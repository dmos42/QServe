from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.canonical import hash_value
from app.config import get_settings
from app.main import JsonBodyLimitMiddleware, app
from app.models import (
    Deviation,
    DocumentTemplate,
    ImportBatch,
    Protocol,
    RateLimitBucket,
    Role,
    Signature,
    Site,
    User,
    UserRole,
    WorkflowDefinition,
)
from app.services.acceptance import evaluate_acceptance
from app.services.import_scopes import sync_batch_scopes
from app.services.mfa import encrypt_secret, new_secret
from app.services.signatures import verify_signature
from app.services.spreadsheet import spreadsheet_cell
from app.services.workflow_tasks import resolve_assignees
from tests.conftest import (
    PASSWORD,
    Environment,
    create_asset,
    create_effective_template,
    create_running_protocol,
    template_content,
)
from tests.test_reports import post_result
from tests.test_workflows import create_protocol_with_workflow


def test_mfa_enrollment_requires_current_password(env: Environment) -> None:
    missing = env.client.post("/api/auth/mfa/enroll", json={}, headers=env.headers("author"))
    assert missing.status_code == 422

    wrong = env.client.post(
        "/api/auth/mfa/enroll",
        json={"password": "wrong-password"},
        headers=env.headers("author"),
    )
    assert wrong.status_code == 401


def test_mfa_enable_requires_current_password(env: Environment) -> None:
    user = env.users["author"]
    secret = new_secret()
    user.mfa_secret = encrypt_secret(secret)
    env.db.commit()

    missing = env.client.post(
        "/api/auth/mfa/enable",
        json={"code": pyotp.TOTP(secret).now()},
        headers=env.headers("author"),
    )
    assert missing.status_code == 422

    wrong = env.client.post(
        "/api/auth/mfa/enable",
        json={"password": "wrong-password", "code": pyotp.TOTP(secret).now()},
        headers=env.headers("author"),
    )
    assert wrong.status_code == 401


def test_asset_update_rejects_cycles_and_deleted_parents(env: Environment) -> None:
    root = create_asset(env, code="ROOT")
    child = create_asset(env, code="CHILD", parent_id=UUID(root["id"]))
    cycle = env.client.put(
        f"/api/assets/{root['id']}",
        json={"version": root["version"], "parent_id": child["id"], "change_reason": "Cycle attempt"},
        headers=env.headers("author"),
    )
    assert cycle.status_code == 422

    deleted = create_asset(env, code="DELETED")
    response = env.client.post(
        f"/api/assets/{deleted['id']}/logical-delete",
        params={"reason": "Retired equipment"},
        headers=env.headers("admin"),
    )
    assert response.status_code == 200, response.text
    invalid = env.client.put(
        f"/api/assets/{child['id']}",
        json={
            "version": child["version"],
            "parent_id": deleted["id"],
            "change_reason": "Deleted parent attempt",
        },
        headers=env.headers("author"),
    )
    assert invalid.status_code == 422


def test_asset_update_can_clear_parent(env: Environment) -> None:
    root = create_asset(env, code="ROOT-CLEAR")
    child = create_asset(env, code="CHILD-CLEAR", parent_id=UUID(root["id"]))
    response = env.client.put(
        f"/api/assets/{child['id']}",
        json={"version": child["version"], "parent_id": None, "change_reason": "Remove hierarchy"},
        headers=env.headers("author"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["parent_id"] is None


def test_protocol_creation_requires_source_read_permissions(env: Environment) -> None:
    asset = create_asset(env)
    template = create_effective_template(env)
    role = Role(name="protocol-creator-only", permissions=["protocol.create"])
    user = User(
        username="protocol-creator-only",
        display_name="Protocol creator only",
        password_hash=env.users["author"].password_hash,
        language="en",
    )
    env.db.add_all([role, user])
    env.db.flush()
    env.db.add(UserRole(user_id=user.id, role_id=role.id, site_id=env.site.id, domain="equipment"))
    env.db.commit()

    response = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"]},
        headers=env.headers(user.username),
    )
    assert response.status_code == 403


def test_global_library_is_shared_read_only_for_site_scopes(env: Environment) -> None:
    asset = create_asset(env)
    template = DocumentTemplate(
        code="GLOBAL-IQOQ",
        version=1,
        domain="equipment",
        site_id=None,
        status="effective",
        content=template_content(),
        content_hash=hash_value(template_content()),
        created_by=env.users["admin"].id,
    )
    workflow = WorkflowDefinition(
        code="GLOBAL-WF",
        version=1,
        domain="equipment",
        site_id=None,
        status="effective",
        definition={"transitions": {"draft": ["in_review"]}, "tasks": []},
        content_hash="2" * 64,
        created_by=env.users["admin"].id,
    )
    role = Role(
        name="global-library-reader",
        permissions=[
            "asset.read",
            "protocol.create",
            "template.read",
            "template.create",
            "workflow.read",
            "workflow.create",
        ],
    )
    user = User(
        username="global-library-reader",
        display_name="Global library reader",
        password_hash=env.users["author"].password_hash,
        language="en",
    )
    env.db.add_all([template, workflow, role, user])
    env.db.flush()
    env.db.add(UserRole(user_id=user.id, role_id=role.id, site_id=env.site.id, domain="equipment"))
    env.db.commit()
    headers = env.headers(user.username)

    listing = env.client.get(
        "/api/templates", params={"site_id": str(env.site.id)}, headers=headers
    )
    assert listing.status_code == 200, listing.text
    assert [item["code"] for item in listing.json()] == ["GLOBAL-IQOQ"]
    detail = env.client.get(f"/api/templates/{template.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    workflow_detail = env.client.get(f"/api/workflows/{workflow.id}", headers=headers)
    assert workflow_detail.status_code == 200, workflow_detail.text

    created = env.client.post(
        "/api/protocols",
        json={
            "template_id": str(template.id),
            "workflow_id": str(workflow.id),
            "asset_id": asset["id"],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text

    forbidden_template = env.client.post(
        "/api/templates",
        json={"code": "GLOBAL-WRITE", "domain": "equipment", "site_id": None, "content": template_content()},
        headers=headers,
    )
    assert forbidden_template.status_code == 403
    forbidden_workflow = env.client.post(
        "/api/workflows",
        json={
            "code": "GLOBAL-WRITE",
            "domain": "equipment",
            "site_id": None,
            "definition": {"transitions": {"draft": ["in_review"]}, "tasks": []},
        },
        headers=headers,
    )
    assert forbidden_workflow.status_code == 403


def test_acceptance_boolean_operators_short_circuit() -> None:
    assert evaluate_acceptance({"expression": "value > 0 and 10 / value > 1"}, 0) == "non_conformant"
    assert evaluate_acceptance({"expression": "value == 0 or 10 / value > 1"}, 0) == "conformant"


def test_invalid_template_expression_returns_422(env: Environment) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    content = template_content()
    content["steps"][0]["acceptance"] = {"expression": "value >"}
    response = client.post(
        "/api/templates",
        json={"code": "INVALID-EXPRESSION", "domain": "equipment", "site_id": str(env.site.id), "content": content},
        headers=env.headers("author"),
    )
    assert response.status_code == 422, response.text


def test_result_and_deviation_signatures_verify_current_record(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    result = post_result(env, protocol["id"], "pressure", 2)
    signed_result = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": result["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    assert signed_result.status_code == 201, signed_result.text
    verified_result = env.client.get(
        f"/api/signatures/{signed_result.json()['id']}/verify", headers=env.headers("auditor")
    )
    assert verified_result.status_code == 200, verified_result.text
    assert verified_result.json()["current_record_signed"] is True
    assert verified_result.json()["valid"] is True

    created = env.client.post(
        "/api/deviations",
        json={
            "protocol_id": protocol["id"],
            "step_key": "pressure",
            "description": "Pressure outside expected range",
            "impact": {"product": False},
            "justification": "Assessment required",
        },
        headers=env.headers("executor"),
    )
    assert created.status_code == 201, created.text
    reviewed = env.client.post(
        f"/api/deviations/{created.json()['id']}/review",
        json={"target": "approved", "reason": "Impact accepted", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert reviewed.status_code == 200, reviewed.text
    signature_id = reviewed.json()["signature"]["id"]
    verified = env.client.get(
        f"/api/signatures/{signature_id}/verify", headers=env.headers("auditor")
    )
    assert verified.json()["current_record_signed"] is True
    assert verified.json()["valid"] is True

    deviation = env.db.get(Deviation, UUID(created.json()["id"]))
    assert deviation is not None
    deviation.description = "Changed after signature"
    deviation.version += 1
    env.db.commit()
    stale = env.client.get(
        f"/api/signatures/{signature_id}/verify", headers=env.headers("auditor")
    )
    assert stale.json()["current_record_signed"] is False
    assert stale.json()["valid"] is False


def test_spreadsheet_cells_neutralize_formula_prefixes() -> None:
    for value in (
        "=2+2",
        "+2",
        "-2",
        "@command",
        "\t=2+2",
        "\r=2+2",
        "\n=2+2",
        "  =2+2",
        "\u3000=2+2",
        "＝2+2",
        "＋2",
        "－2",
        "＠command",
        "\0=2+2",
    ):
        assert spreadsheet_cell(value) == f"'{value}"
    for value in ("", "ordinary text", "'already-safe", "1+1", "text = 2", "  ordinary"):
        assert spreadsheet_cell(value) == value


def test_signature_verification_does_not_lock_record(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    protocol, _ = create_running_protocol(env)
    result = post_result(env, protocol["id"], "pressure", 2)
    signed = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": result["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    assert signed.status_code == 201, signed.text
    signature = env.db.get(Signature, UUID(signed.json()["id"]))
    assert signature is not None
    original_scalar = Session.scalar

    def checked_scalar(
        session: Session, statement: Any, *args: Any, **kwargs: Any
    ) -> Any:
        assert not getattr(statement, "_for_update_arg", None)
        return original_scalar(session, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "scalar", checked_scalar)
    verified = verify_signature(env.db, signature)
    assert verified["valid"] is True


def test_signature_list_authorizes_scope_even_when_empty(env: Environment) -> None:
    created = env.client.post(
        "/api/templates",
        json={
            "code": "EMPTY-SIGNATURES",
            "domain": "equipment",
            "site_id": str(env.site.id),
            "content": template_content(),
        },
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    template = created.json()
    response = env.client.get(
        "/api/signatures",
        params={"entity_type": "template", "entity_id": template["id"]},
        headers=env.headers("executor"),
    )
    assert response.status_code == 403, response.text
    unsupported = env.client.get(
        "/api/signatures",
        params={"entity_type": "unknown", "entity_id": template["id"]},
        headers=env.headers("auditor"),
    )
    assert unsupported.status_code == 422, unsupported.text


def test_signature_authorization_precedes_password_verification(env: Environment) -> None:
    template = create_effective_template(env)
    response = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "template",
            "entity_id": template["id"],
            "meaning": "approval",
            "password": "wrong-password",
        },
        headers=env.headers("auditor"),
    )
    assert response.status_code == 403


def test_every_protocol_transition_advances_concurrency_version(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "suspended", "reason": "Equipment alarm"},
        headers=env.headers("executor"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == protocol["version"] + 1


def test_import_access_is_revoked_with_role_scope(env: Environment) -> None:
    other_site = Site(code="OTHER", name="Other")
    env.db.add(other_site)
    env.db.flush()
    batch = ImportBatch(
        original_name="scope.csv",
        sha256="1" * 64,
        storage_uri="memory://scope.csv",
        kind="assets",
        mapping={},
        status="completed",
        report={"scopes": [{"site_id": str(env.site.id), "domain": "equipment"}]},
        created_by=env.users["author"].id,
    )
    env.db.add(batch)
    env.db.commit()
    path = f"/api/imports/{batch.id}"
    assert env.client.get(path, headers=env.headers("author")).status_code == 200

    env.users["author"].roles[0].site_id = other_site.id
    env.db.commit()
    revoked = env.client.get(path, headers=env.headers("author"))
    assert revoked.status_code == 403


def test_import_list_finds_accessible_batch_beyond_unauthorized_page(env: Environment) -> None:
    env.users["author"].roles[0].domain = "equipment"
    now = datetime.now(UTC)
    batches = [
        ImportBatch(
            original_name=f"hidden-{index}.csv",
            sha256=f"{index + 1:064d}",
            storage_uri=f"memory://hidden-{index}.csv",
            kind="assets",
            mapping={},
            status="completed",
            report={"scopes": [{"site_id": str(env.site.id), "domain": "hidden"}]},
            created_by=env.users["admin"].id,
            created_at=now + timedelta(minutes=index + 1),
        )
        for index in range(200)
    ]
    accessible = ImportBatch(
        original_name="accessible.csv",
        sha256="f" * 64,
        storage_uri="memory://accessible.csv",
        kind="assets",
        mapping={},
        status="completed",
        report={"scopes": [{"site_id": str(env.site.id), "domain": "equipment"}]},
        created_by=env.users["admin"].id,
        created_at=now,
    )
    env.db.add_all([*batches, accessible])
    env.db.flush()
    for batch in [*batches, accessible]:
        sync_batch_scopes(env.db, batch.id, batch.report["scopes"])
    env.db.commit()

    response = env.client.get("/api/imports", headers=env.headers("author"))
    assert response.status_code == 200, response.text
    assert [item["original_name"] for item in response.json()] == ["accessible.csv"]


def test_expired_role_does_not_resolve_workflow_assignee(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    stored = env.db.get(Protocol, UUID(protocol["id"]))
    assert stored is not None
    approver = env.users["approver"]
    approver.roles[0].expires_at = datetime.now(UTC) - timedelta(minutes=1)
    executor_role = env.db.scalar(select(Role).where(Role.name == "executant"))
    assert executor_role is not None
    env.db.add(UserRole(user_id=approver.id, role_id=executor_role.id, site_id=env.site.id))
    env.db.commit()
    env.db.expire_all()

    with pytest.raises(ValueError, match="No active assignee"):
        resolve_assignees(env.db, stored, {"assignee_roles": ["aq"]})


def test_my_tasks_inbox_is_assignee_and_scope_filtered(env: Environment) -> None:
    _, tasks = create_protocol_with_workflow(env)
    response = env.client.get("/api/tasks", headers=env.headers("approver"))
    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()] == [tasks["aq_parallel"]["id"]]
    assert response.json()[0]["protocol_code"]
    assert all(item["assignee_id"] == str(env.users["approver"].id) for item in response.json())


def test_request_id_cache_and_json_body_limits(env: Environment) -> None:
    headers = env.headers("author")
    long_request = env.client.get(
        "/api/auth/me", headers={**headers, "X-Request-ID": "x" * 81}
    )
    assert long_request.status_code == 400

    response = env.client.get("/api/auth/me", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"

    oversized = env.client.post(
        "/api/auth/login",
        content=b'{"username":"' + b"a" * (1024 * 1024) + b'","password":"x","device_id":"device-oversized"}',
        headers={"Content-Type": "application/json"},
    )
    assert oversized.status_code == 413


def test_mfa_reauthentication_is_rate_limited(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_sensitive", 2)
    env.db.query(RateLimitBucket).delete()
    env.db.commit()
    statuses = []
    for _ in range(3):
        response = env.client.post(
            "/api/auth/mfa/enroll",
            json={"password": "wrong-password"},
            headers=env.headers("author"),
        )
        statuses.append(response.status_code)
    assert statuses == [401, 401, 429]


def test_signature_reauthentication_is_rate_limited(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    template = create_effective_template(env)
    monkeypatch.setattr(get_settings(), "rate_limit_sensitive", 2)
    env.db.query(RateLimitBucket).delete()
    env.db.commit()
    statuses = []
    for _ in range(3):
        response = env.client.post(
            "/api/signatures",
            json={
                "entity_type": "template",
                "entity_id": template["id"],
                "meaning": "approval",
                "password": "wrong-password",
            },
            headers=env.headers("auditor"),
        )
        statuses.append(response.status_code)
    assert statuses == [403, 403, 429]


def test_qr_cache_remains_private(env: Environment) -> None:
    asset = create_asset(env)
    response = env.client.get(f"/api/assets/{asset['id']}/qr", headers=env.headers("author"))
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, max-age=3600"


@pytest.mark.asyncio
async def test_json_limit_applies_without_content_length() -> None:
    called = False

    async def downstream(scope: object, receive: object, send: object) -> None:
        nonlocal called
        called = True

    middleware = JsonBodyLimitMiddleware(downstream)
    messages = [
        {"type": "http.request", "body": b"x" * (600 * 1024), "more_body": True},
        {"type": "http.request", "body": b"y" * (600 * 1024), "more_body": False},
    ]
    sent = []

    async def receive() -> dict[str, object]:
        return messages.pop(0)

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/login",
        "headers": [(b"content-type", b"application/json")],
    }
    await middleware(scope, receive, send)
    assert not called
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 413
