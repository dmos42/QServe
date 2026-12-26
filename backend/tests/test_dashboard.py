from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models import Asset, Deviation, DeviationStatus, Protocol, WorkflowTask
from tests.conftest import Environment, create_asset
from tests.test_workflows import create_protocol_with_workflow


def test_dashboard_metrics_and_filters(env: Environment) -> None:
    protocol, _ = create_protocol_with_workflow(env)
    now = datetime.now(UTC)
    db_protocol = env.db.get(Protocol, UUID(protocol["id"]))
    assert db_protocol is not None
    db_protocol.created_at = now - timedelta(hours=2)
    asset = create_asset(env, code="DASHBOARD-ASSET")
    db_asset = env.db.get(Asset, UUID(asset["id"]))
    assert db_asset is not None
    db_asset.created_at = now - timedelta(hours=2)
    tasks = env.db.scalars(
        select(WorkflowTask).where(WorkflowTask.protocol_id == db_protocol.id)
    ).all()
    assert len(tasks) == 3
    for task in tasks:
        task.created_at = now - timedelta(hours=2)
        task.due_at = now - timedelta(hours=1)
    completed = tasks[0]
    completed.status = "completed"
    completed.completed_at = now - timedelta(minutes=30)
    env.db.add_all(
        [
            Deviation(
                protocol_id=db_protocol.id,
                step_key="temperature",
                description="Open overdue deviation",
                impact={},
                justification="Open assessment",
                status=DeviationStatus.OPEN,
                created_by=env.users["executor"].id,
                due_at=now - timedelta(hours=1),
                created_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=2),
            ),
            Deviation(
                protocol_id=db_protocol.id,
                step_key="pressure",
                description="Approved deviation",
                impact={},
                justification="Approved assessment",
                status=DeviationStatus.APPROVED,
                created_by=env.users["executor"].id,
                approved_by=env.users["approver"].id,
                approved_at=now - timedelta(hours=1),
                created_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
            ),
        ]
    )
    env.db.commit()
    response = env.client.get("/api/dashboard", headers=env.headers("author"))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["counts"]["protocols"] == 1
    assert payload["counts"]["pending_tasks"] == 2
    assert payload["counts"]["overdue_tasks"] == 2
    assert payload["counts"]["closed_deviations"] == 1
    assert payload["counts"]["overdue_deviations"] == 1
    assert payload["task_stages"] == [
        {
            "stage": "in_review",
            "total": 3,
            "pending": 2,
            "overdue": 2,
            "completed": 1,
            "average_completion_seconds": 5400.0,
        }
    ]
    metrics = payload["deviation_metrics"]
    assert metrics["by_status"] == {"open": 1, "approved": 1}
    assert metrics["by_domain"] == {"equipment": {"open": 1, "approved": 1}}
    assert metrics["average_closure_seconds"] == pytest.approx(3600.0, abs=0.001)
    assert metrics["overdue_open"] == 1
    responsible = env.client.get(
        "/api/dashboard",
        params={"responsible_id": str(env.users["reviewer"].id)},
        headers=env.headers("author"),
    )
    assert responsible.status_code == 200, responsible.text
    assert responsible.json()["counts"]["protocols"] == 0
    assert responsible.json()["counts"]["assets"] == 0
    assert responsible.json()["counts"]["pending_tasks"] == 1
    assert responsible.json()["task_stages"][0]["total"] == 1
    start = now - timedelta(minutes=30)
    filtered = env.client.get(
        "/api/dashboard",
        params={"start_at": start.isoformat()},
        headers=env.headers("author"),
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["counts"]["protocols"] == 0
    assert filtered.json()["counts"]["pending_tasks"] == 0
    assert filtered.json()["counts"]["open_deviations"] == 0
    naive = env.client.get(
        "/api/dashboard",
        params={"start_at": "2026-01-01T00:00:00"},
        headers=env.headers("author"),
    )
    assert naive.status_code == 422
    invalid = env.client.get(
        "/api/dashboard",
        params={"start_at": now.isoformat(), "end_at": (now - timedelta(days=1)).isoformat()},
        headers=env.headers("author"),
    )
    assert invalid.status_code == 422
