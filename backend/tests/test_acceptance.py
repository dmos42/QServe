import pytest

from app.services.acceptance import (
    evaluate_acceptance,
    validate_expression,
    validate_template_content,
)
from tests.conftest import template_content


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
