from typing import Any

from sqlalchemy import select

from app.models import AuditEvent, WorkflowTask
from tests.conftest import PASSWORD, Environment, create_asset, create_effective_template


def definition(env: Environment) -> dict[str, Any]:
    return {
        "transitions": {
            "draft": ["in_review"],
            "in_review": ["approved"],
            "approved": ["in_progress"],
        },
        "tasks": [
            {
                "key": "aq_parallel",
                "stage": "in_review",
                "mode": "parallel",
                "assignees": [str(env.users["approver"].id)],
                "required": True,
                "signature_required": True,
                "due_days": 0,
            },
            {
                "key": "review_sequential_1",
                "stage": "in_review",
                "mode": "sequential",
                "assignees": [str(env.users["reviewer"].id)],
                "required": True,
            },
            {
                "key": "review_sequential_2",
                "stage": "in_review",
                "mode": "sequential",
                "assignees": [str(env.users["second"].id)],
                "required": True,
            },
        ],
    }


def create_protocol_with_workflow(
    env: Environment,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    created = env.client.post(
        "/api/workflows",
        json={
            "code": "IQOQ-WF",
            "domain": "equipment",
            "site_id": str(env.site.id),
            "definition": definition(env),
        },
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    workflow = created.json()
    for target, username in (
        ("in_review", "author"),
        ("approved", "approver"),
        ("effective", "approver"),
    ):
        payload: dict[str, Any] = {"target": target}
        if target in {"approved", "effective"}:
            payload["password"] = PASSWORD
        response = env.client.post(
            f"/api/workflows/{workflow['id']}/status", json=payload, headers=env.headers(username)
        )
        assert response.status_code == 200, response.text
    asset = create_asset(env)
    template = create_effective_template(env)
    protocol_response = env.client.post(
        "/api/protocols",
        json={
            "template_id": template["id"],
            "asset_id": asset["id"],
            "workflow_id": workflow["id"],
        },
        headers=env.headers("author"),
    )
    assert protocol_response.status_code == 201, protocol_response.text
    protocol = protocol_response.json()
    assert protocol["workflow_hash"]
    submitted = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    assert submitted.status_code == 200, submitted.text
    tasks = env.client.get(
        "/api/tasks", params={"protocol_id": protocol["id"]}, headers=env.headers("author")
    )
    assert tasks.status_code == 200, tasks.text
    return protocol, {task["step_key"]: task for task in tasks.json()}


def complete(env: Environment, task: dict[str, Any], username: str, password: str | None = None):
    payload = {"password": password} if password else {}
    return env.client.post(
        f"/api/tasks/{task['id']}/complete", json=payload, headers=env.headers(username)
    )


def test_parallel_sequential_tasks_and_signed_completion(env: Environment) -> None:
    protocol, tasks = create_protocol_with_workflow(env)
    assert set(tasks) == {"aq_parallel", "review_sequential_1", "review_sequential_2"}
    early = complete(env, tasks["review_sequential_2"], "second")
    assert early.status_code == 409
    blocked = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert blocked.status_code == 409
    assert complete(env, tasks["review_sequential_1"], "reviewer").status_code == 200
    assert complete(env, tasks["review_sequential_2"], "second").status_code == 200
    parallel = complete(env, tasks["aq_parallel"], "approver", PASSWORD)
    assert parallel.status_code == 200, parallel.text
    signature_id = parallel.json()["signature"]["id"]
    verified = env.client.get(
        f"/api/signatures/{signature_id}/verify", headers=env.headers("auditor")
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["current_record_signed"] is True
    approved = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert approved.status_code == 200, approved.text
    signatures = env.client.get(
        "/api/signatures",
        params={"entity_type": "protocol", "entity_id": protocol["id"]},
        headers=env.headers("auditor"),
    )
    assert signatures.status_code == 200, signatures.text
    protocol_signature = signatures.json()[0]["id"]
    before_transition = env.client.get(
        f"/api/signatures/{protocol_signature}/verify", headers=env.headers("auditor")
    )
    assert before_transition.json()["current_record_signed"] is True
    started = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_progress"},
        headers=env.headers("executor"),
    )
    assert started.status_code == 200, started.text
    after_transition = env.client.get(
        f"/api/signatures/{protocol_signature}/verify", headers=env.headers("auditor")
    )
    assert after_transition.json()["current_record_signed"] is False


def test_delegation_is_audited_and_changes_assignee(env: Environment) -> None:
    _, tasks = create_protocol_with_workflow(env)
    task = tasks["aq_parallel"]
    delegated = env.client.post(
        f"/api/tasks/{task['id']}/delegate",
        json={"assignee_id": str(env.users["reviewer"].id), "reason": "Planned absence"},
        headers=env.headers("approver"),
    )
    assert delegated.status_code == 200, delegated.text
    assert delegated.json()["assignee_id"] == str(env.users["reviewer"].id)
    assert delegated.json()["version"] == 2
    assert complete(env, task, "approver", PASSWORD).status_code == 403
    assert complete(env, delegated.json(), "reviewer", PASSWORD).status_code == 200
    assert (
        env.client.post(
            f"/api/tasks/{task['id']}/delegate",
            json={"assignee_id": str(env.users["second"].id), "reason": "Too late"},
            headers=env.headers("admin"),
        ).status_code
        == 409
    )
    events = env.client.get(
        "/api/audit",
        params={
            "entity_type": "workflow_task",
            "entity_id": task["id"],
            "site_id": str(env.site.id),
        },
        headers=env.headers("auditor"),
    )
    assert events.status_code == 200
    assert any(event["action"] == "workflow_task.delegated" for event in events.json())


def test_invalid_workflow_definition_is_rejected(env: Environment) -> None:
    invalid = definition(env)
    invalid["transitions"] = {"draft": ["not_a_status"]}
    response = env.client.post(
        "/api/workflows",
        json={
            "code": "BAD-WF",
            "domain": "equipment",
            "site_id": str(env.site.id),
            "definition": invalid,
        },
        headers=env.headers("author"),
    )
    assert response.status_code == 422
    assert env.db.scalars(select(WorkflowTask)).all() == []
    assert (
        env.db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.created")).all()
        == []
    )
