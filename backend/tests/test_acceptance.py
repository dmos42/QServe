import json
from pathlib import Path
from typing import Any

import pytest

from app.services.acceptance import (
    evaluate_acceptance,
    evaluate_expression,
    validate_expression,
    validate_template_content,
)
from tests.conftest import Environment, template_content


def acceptance_rule_cases() -> dict[str, list[dict[str, Any]]]:
    path = Path(__file__).resolve().parents[2] / "frontend" / "tests" / "acceptance-rules.json"
    return json.loads(path.read_text())


def test_acceptance_operators_and_expression() -> None:
    assert evaluate_acceptance({"operator": "between", "min": 18, "max": 25}, 20) == "conformant"
    assert (
        evaluate_acceptance({"operator": "between", "min": 18, "max": 25}, 26) == "non_conformant"
    )
    assert evaluate_acceptance({"expression": "value >= 1 and value <= 3"}, 2) == "conformant"
    assert evaluate_acceptance({"operator": "eq", "value": "OK"}, "OK") == "conformant"
    assert evaluate_acceptance({"operator": "gt", "value": 2}, float("nan")) == "error"


def test_expression_rejects_code_execution() -> None:
    for expression in (
        "__import__('os').system('id')",
        "value.__class__",
        "open('/etc/passwd')",
        "value if value else 1",
    ):
        with pytest.raises((ValueError, SyntaxError)):
            validate_expression(expression)


def test_template_validation_requires_bilingual_unique_steps() -> None:
    content = template_content()
    validate_template_content(content)
    content["steps"][1]["key"] = "temperature"
    with pytest.raises(ValueError):
        validate_template_content(content)


def test_shared_frontend_acceptance_cases() -> None:
    path = Path(__file__).resolve().parents[2] / "frontend" / "tests" / "acceptance-cases.json"
    cases = json.loads(path.read_text())
    for case in cases:
        try:
            result = evaluate_expression(case["expression"], case["value"])
        except (ArithmeticError, TypeError, ValueError, SyntaxError, RecursionError) as exc:
            assert case.get("error") is True, (case, exc)
            continue
        assert case.get("error") is not True, (case, result)
        if isinstance(case["expected"], bool):
            assert result is case["expected"], case
        else:
            assert result == case["expected"], case


def test_contains_requires_text_on_both_sides() -> None:
    assert evaluate_acceptance({"operator": "contains", "value": "OK"}, "OKAY") == "conformant"
    assert evaluate_acceptance({"operator": "contains", "value": "OK"}, "KO") == "non_conformant"
    assert evaluate_acceptance({"operator": "contains", "value": "1"}, 1) == "error"
    assert evaluate_acceptance({"operator": "contains", "value": 1}, "1") == "error"


def test_shared_acceptance_rule_schema_and_evaluation() -> None:
    cases = acceptance_rule_cases()
    for rule in cases["valid"]:
        content = template_content()
        content["steps"][0]["acceptance"] = rule
        validate_template_content(content)
    for rule in cases["invalid"]:
        content = template_content()
        content["steps"][0]["acceptance"] = rule
        with pytest.raises(ValueError):
            validate_template_content(content)
        assert evaluate_acceptance(rule, 1) == "error", rule
    for case in cases["evaluation"]:
        assert evaluate_acceptance(case["rule"], case["value"]) == case["expected"], case


def test_template_api_rejects_every_invalid_shared_rule(env: Environment) -> None:
    for index, rule in enumerate(acceptance_rule_cases()["invalid"]):
        content = template_content()
        content["steps"][0]["acceptance"] = rule
        response = env.client.post(
            "/api/templates",
            json={
                "code": f"INVALID-RULE-{index}",
                "domain": "equipment",
                "site_id": str(env.site.id),
                "content": content,
            },
            headers=env.headers("author"),
        )
        assert response.status_code == 422, (rule, response.text)
