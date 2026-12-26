from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.models import Signature
from app.services.workflow import has_signature
from tests.conftest import (
    PASSWORD,
    Environment,
    create_asset,
    create_effective_template,
    create_running_protocol,
    template_content,
)
from tests.test_workflows import create_protocol_with_workflow


def post_result(
    env: Environment,
    protocol_id: str,
    step: str,
    value: object,
    base_version: int = 0,
    reason: str | None = None,
) -> dict:
    payload = {
        "step_key": step,
        "value": value,
        "base_version": base_version,
        "correction_reason": reason,
    }
    response = env.client.post(
        f"/api/protocols/{protocol_id}/results",
        json=payload,
        headers=env.headers("executor"),
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_deviation(
    env: Environment, protocol_id: str, step: str, description: str, due_at: datetime | None = None
) -> dict:
    response = env.client.post(
        "/api/deviations",
        json={
            "protocol_id": protocol_id,
            "step_key": step,
            "description": description,
            "impact": {"result": True},
            "justification": "Controlled impact assessment",
            "due_at": due_at.isoformat() if due_at else None,
        },
        headers=env.headers("executor"),
    )
    assert response.status_code == 201, response.text
    return response.json()


def approve_deviation(env: Environment, deviation_id: str) -> None:
    response = env.client.post(
        f"/api/deviations/{deviation_id}/review",
        json={"target": "approved", "reason": "Impact accepted", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert response.status_code == 200, response.text


def test_conclusion_proposal_and_global_deviation_tracking(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    protocol_id = protocol["id"]
    post_result(env, protocol_id, "temperature", 20)
    post_result(env, protocol_id, "pressure", 2)
    post_result(env, protocol_id, "visual", "OK")
    proposal = env.client.get(
        f"/api/reports/protocols/{protocol_id}/conclusion?language=en",
        headers=env.headers("author"),
    )
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["code"] == "conformant"
    deviation = create_deviation(
        env,
        protocol_id,
        "temperature",
        "Overdue controlled deviation",
        datetime.now(UTC) - timedelta(hours=1),
    )
    assert deviation["is_overdue"] is True
    proposal = env.client.get(
        f"/api/reports/protocols/{protocol_id}/conclusion?language=fr",
        headers=env.headers("author"),
    )
    assert proposal.json()["code"] == "pending_deviation"
    tracked = env.client.get(
        "/api/deviations",
        params={
            "status": "open",
            "overdue": "true",
            "site_id": str(env.site.id),
            "created_by": str(env.users["executor"].id),
        },
        headers=env.headers("auditor"),
    )
    assert tracked.status_code == 200, tracked.text
    assert [item["id"] for item in tracked.json()] == [deviation["id"]]
    excluded = env.client.get(
        "/api/deviations",
        params={"created_by": str(env.users["author"].id)},
        headers=env.headers("auditor"),
    )
    assert excluded.status_code == 200
    assert excluded.json() == []
    approve_deviation(env, deviation["id"])
    proposal = env.client.get(
        f"/api/reports/protocols/{protocol_id}/conclusion?language=en",
        headers=env.headers("author"),
    )
    assert proposal.json()["code"] == "conformant_with_approved_deviation"
    post_result(env, protocol_id, "visual", "KO", base_version=1, reason="Corrected observation")
    proposal = env.client.get(
        f"/api/reports/protocols/{protocol_id}/conclusion?language=en",
        headers=env.headers("author"),
    )
    assert proposal.json()["code"] == "non_conformant"
    visual_deviation = create_deviation(env, protocol_id, "visual", "Visual non-conformance")
    approve_deviation(env, visual_deviation["id"])
    proposal = env.client.get(
        f"/api/reports/protocols/{protocol_id}/conclusion?language=en",
        headers=env.headers("author"),
    )
    assert proposal.json()["code"] == "non_conformant_with_approved_deviation"
    assert proposal.json()["non_conformant_steps"] == ["visual"]


def test_review_rejection_and_return_require_reason_and_role(env: Environment) -> None:
    asset = create_asset(env)
    template = create_effective_template(env)
    created = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"]},
        headers=env.headers("author"),
    )
    protocol_id = created.json()["id"]
    submitted = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    assert submitted.status_code == 200
    rejected = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "rejected"},
        headers=env.headers("reviewer"),
    )
    assert rejected.status_code == 422
    rejected = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "rejected", "reason": "Incomplete technical evidence"},
        headers=env.headers("reviewer"),
    )
    assert rejected.status_code == 200, rejected.text
    returned = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "draft"},
        headers=env.headers("reviewer"),
    )
    assert returned.status_code == 422
    returned = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "draft", "reason": "Controlled rework"},
        headers=env.headers("reviewer"),
    )
    assert returned.status_code == 200, returned.text


def test_task_assignment_and_deduplicated_reminders(env: Environment) -> None:
    create_protocol_with_workflow(env)
    assigned = env.client.get("/api/notifications", headers=env.headers("approver"))
    assert assigned.status_code == 200
    assert any(
        item["kind"] == "workflow.task.assigned" and "aq_parallel" in item["body"]
        for item in assigned.json()
    )
    first = env.client.post(
        "/api/tasks/reminders/evaluate?days=0", json={}, headers=env.headers("approver")
    )
    assert first.status_code == 200, first.text
    assert first.json() == {"candidates": 1, "notifications_created": 1}
    second = env.client.post(
        "/api/tasks/reminders/evaluate?days=0", json={}, headers=env.headers("approver")
    )
    assert second.status_code == 200
    assert second.json() == {"candidates": 1, "notifications_created": 0}
    notifications = env.client.get("/api/notifications", headers=env.headers("approver"))
    assert sum(item["kind"] == "workflow.task.reminder" for item in notifications.json()) == 1


def test_tampered_signature_does_not_satisfy_closure_prerequisite(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    result = post_result(env, protocol["id"], "pressure", 2)
    created = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": result["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    assert created.status_code == 201, created.text
    signature = env.db.get(Signature, UUID(created.json()["id"]))
    assert signature is not None
    assert has_signature(env.db, "result", signature.entity_id, "verification") is not None
    env.db.execute(
        Signature.__table__.update()
        .where(Signature.__table__.c.id == signature.id)
        .values(detached_signature="AA==")
    )
    env.db.expire_all()
    assert has_signature(env.db, "result", str(signature.entity_id), "verification") is None


def test_report_requires_synchronized_matching_attachment(env: Environment) -> None:
    content = template_content()
    content["steps"].append(
        {
            "key": "evidence",
            "type": "attachment",
            "labels": {"fr": "Preuve", "en": "Evidence"},
        }
    )
    protocol, _ = create_running_protocol(env, content)
    protocol_id = protocol["id"]
    post_result(env, protocol_id, "temperature", 20)
    post_result(env, protocol_id, "pressure", 2)
    post_result(env, protocol_id, "visual", "OK")
    evidence = b"controlled evidence\n"
    result = post_result(
        env,
        protocol_id,
        "evidence",
        {"name": "evidence.txt", "media_type": "text/plain", "size": len(evidence)},
    )
    for target, username in (("results_review", "executor"), ("report_draft", "reviewer")):
        response = env.client.post(
            f"/api/protocols/{protocol_id}/status",
            json={"target": target},
            headers=env.headers(username),
        )
        assert response.status_code == 200, response.text
    blocked = env.client.post(
        f"/api/reports/protocols/{protocol_id}",
        json={"language": "en", "conclusion": "Conformant"},
        headers=env.headers("author"),
    )
    assert blocked.status_code == 409
    assert "attachment" in blocked.json()["detail"]
    upload = env.client.post(
        "/api/attachments",
        data={"protocol_id": protocol_id, "result_id": result["id"]},
        files={"file": ("evidence.txt", evidence, "text/plain")},
        headers=env.headers("executor"),
    )
    assert upload.status_code == 201, upload.text
    created = env.client.post(
        f"/api/reports/protocols/{protocol_id}",
        json={"language": "en", "conclusion": "Conformant"},
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    assert created.json()["proposed_conclusion"]["code"] == "conformant"
