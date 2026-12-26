import json
from pathlib import Path
from typing import Any

import pytest

from app.services.acceptance import validate_template_content
from app.services.fields import validate_field_value
from tests.conftest import (
    PASSWORD,
    Environment,
    create_asset,
    create_effective_template,
    template_content,
)

FIXTURES = Path(__file__).resolve().parents[2] / "frontend" / "tests"


def test_shared_field_cases() -> None:
    cases = json.loads((FIXTURES / "field-cases.json").read_text())
    for case in cases:
        try:
            validate_field_value(case["step"], case["value"], allow_null=case.get("allow_null", False))
        except (KeyError, TypeError, ValueError) as exc:
            assert case["valid"] is False, (case, exc)
        else:
            assert case["valid"] is True, case


def test_shared_template_cases() -> None:
    cases = json.loads((FIXTURES / "template-cases.json").read_text())
    for content in cases["valid"]:
        validate_template_content(content)
    for content in cases["invalid"]:
        with pytest.raises((KeyError, TypeError, ValueError)):
            validate_template_content(content)


def test_prefill_is_resolved_signed_and_used_when_value_is_omitted(env: Environment) -> None:
    asset = create_asset(env)
    updated = env.client.put(
        f"/api/assets/{asset['id']}",
        json={
            "version": 1,
            "attributes": {"target_temperature": 21.5},
            "change_reason": "Controlled target value",
        },
        headers=env.headers("author"),
    )
    assert updated.status_code == 200, updated.text
    content = template_content()
    content["steps"][0]["prefill"] = {
        "source": "asset",
        "field": "attribute",
        "attribute": "target_temperature",
    }
    template = create_effective_template(env, content)
    created = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"]},
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    protocol = created.json()
    assert protocol["prefill_values"] == {"temperature": 21.5}
    assert protocol["content_hash"] == template["content_hash"]
    for target, username, password in (
        ("in_review", "author", None),
        ("approved", "approver", PASSWORD),
        ("in_progress", "executor", None),
    ):
        payload: dict[str, Any] = {"target": target}
        if password:
            payload["password"] = password
        response = env.client.post(
            f"/api/protocols/{protocol['id']}/status",
            json=payload,
            headers=env.headers(username),
        )
        assert response.status_code == 200, response.text
    package = env.client.post(
        f"/api/protocols/{protocol['id']}/offline-package",
        params={"device_id": "device-executor-0001"},
        headers=env.headers("executor"),
    )
    assert package.status_code == 201, package.text
    assert package.json()["payload"]["protocol"]["prefill_values"] == {"temperature": 21.5}
    result = env.client.post(
        f"/api/protocols/{protocol['id']}/results",
        json={"step_key": "temperature", "base_version": 0, "device_id": "device-executor-0001"},
        headers=env.headers("executor"),
    )
    assert result.status_code == 201, result.text
    assert result.json()["value"] == {"data": 21.5}
    missing = env.client.post(
        f"/api/protocols/{protocol['id']}/results",
        json={"step_key": "pressure", "base_version": 0},
        headers=env.headers("executor"),
    )
    assert missing.status_code == 422


def test_list_values_are_validated_against_controlled_options(env: Environment) -> None:
    from tests.conftest import create_running_protocol

    protocol, _ = create_running_protocol(env)
    for value in ("MAYBE", 1, True, None):
        response = env.client.post(
            f"/api/protocols/{protocol['id']}/results",
            json={"step_key": "visual", "value": value, "base_version": 0},
            headers=env.headers("executor"),
        )
        assert response.status_code == 422, (value, response.text)
