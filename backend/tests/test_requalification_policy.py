from datetime import UTC, datetime, timedelta

from tests.conftest import Environment


def evaluate(env: Environment, **params: object) -> dict:
    response = env.client.post(
        "/api/requalification/evaluate",
        params=params,
        headers=env.headers("approver"),
    )
    assert response.status_code == 200, response.text
    return response.json()


def asset_notifications(env: Environment, code: str) -> list[dict]:
    response = env.client.get("/api/notifications", headers=env.headers("approver"))
    assert response.status_code == 200, response.text
    return [
        item
        for item in response.json()
        if item["kind"] == "requalification" and code in item["body"]
    ]


def update_due(env: Environment, asset_id: str, version: int, due: datetime) -> None:
    response = env.client.put(
        f"/api/assets/{asset_id}",
        json={
            "version": version,
            "qualification_due_at": due.isoformat(),
            "change_reason": "Controlled alert scenario",
        },
        headers=env.headers("author"),
    )
    assert response.status_code == 200, response.text


def test_configurable_thresholds_progress_without_duplicate_notifications(
    env: Environment,
) -> None:
    code = "ALERT-STAGES"
    created = env.client.post(
        "/api/assets",
        json={
            "site_id": str(env.site.id),
            "asset_type": "equipment",
            "code": code,
            "name": "Alert stage equipment",
            "domain": "equipment",
            "qualification_due_at": (datetime.now(UTC) + timedelta(days=80)).isoformat(),
            "alert_thresholds": [90, 30, 7],
            "attributes": {},
        },
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    asset_id = created.json()["id"]

    limited = evaluate(env, days=30)
    assert limited["requalification"] == 0
    assert limited["notifications_created"] == 0

    first = evaluate(env)
    assert first["requalification"] == 1
    assert first["calibration"] == 0
    assert first["stages"] == {"requalification:J90": 1}
    assert first["notifications_created"] > 0
    assert evaluate(env)["notifications_created"] == 0
    assert len(asset_notifications(env, code)) == 1

    update_due(env, asset_id, 1, datetime.now(UTC) + timedelta(days=20))
    second = evaluate(env)
    assert second["stages"] == {"requalification:J30": 1}
    assert second["notifications_created"] > 0
    assert evaluate(env)["notifications_created"] == 0
    assert len(asset_notifications(env, code)) == 2

    update_due(env, asset_id, 2, datetime.now(UTC) - timedelta(days=1))
    third = evaluate(env)
    assert third["stages"] == {"requalification:OVERDUE": 1}
    assert third["notifications_created"] > 0
    assert evaluate(env)["notifications_created"] == 0
    notifications = asset_notifications(env, code)
    assert len(notifications) == 3
    assert {item["body"].rsplit("(", 1)[-1].rstrip(").") for item in notifications} == {
        "J90",
        "J30",
        "OVERDUE",
    }
