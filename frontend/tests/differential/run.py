import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))

from app.canonical import canonical_json
from app.services.acceptance import (
    evaluate_acceptance,
    evaluate_expression,
    validate_template_content,
)
from app.services.fields import validate_field_value


def expression_case(expression: str, value: Any) -> dict[str, Any]:
    try:
        result = evaluate_expression(expression, value)
        expected = {"result": result, "canonical": canonical_json(result).decode()}
    except (ArithmeticError, TypeError, ValueError, SyntaxError, RecursionError) as exc:
        expected = {"error": type(exc).__name__}
    return {
        "kind": "expression",
        "expression": expression,
        "value": value,
        "expected": expected,
    }


def build_cases() -> list[dict[str, Any]]:
    random.seed(20261227)
    values = [None, True, False, 0, 1, -1, 2.5, "", "OK", [], [0], {}, {"a": 1}]
    base_expressions = [
        "value",
        "not value",
        "value and true",
        "value or false",
        "value == value",
        "value != value",
    ]
    cases = [expression_case(expression, 1) for expression in base_expressions]
    for value in values:
        for expression in base_expressions:
            cases.append(expression_case(expression, value))

    numbers = [0, 1, -1, 2, -2, 3, -3, 0.1, -0.1, 1e-16, -1e-16, 2.675, 9e15, -9e15]
    for _ in range(500):
        left = random.choice(numbers)
        right = random.choice(numbers)
        operation = random.choice(["+", "-", "*", "/", "%", "==", "!=", ">", ">=", "<", "<="])
        cases.append(expression_case(f"({left!r}) {operation} ({right!r})", 1))
    for _ in range(250):
        value = random.choice(numbers)
        digits = random.choice([None, -308, -10, -2, 0, 2, 10, 308])
        expression = f"round({value!r})" if digits is None else f"round({value!r}, {digits})"
        cases.append(expression_case(expression, 1))

    expressions = [
        "'\\a\\b\\f\\n\\r\\t\\v\\\\\\\'\\\"'",
        "'\\x41\\101\\u0042\\U00000043'",
        "'\\q'",
        "'\\8'",
        "'\\400'",
        "'\\uD83D\\uDE00'",
        "'\\U0001F600'",
        "'é😀'",
        "true == 1",
        "false == 0",
        "True == 1",
        "False == 0",
        "round(2.675, 2.0)",
        "round(1, 1e2)",
        "round(1, 2.5)",
        "1 < 2 < 3",
        "2 ** 3",
        "None",
        "0o10",
        "0b10",
        "0x10",
        "1__0",
        "1_",
        "1e",
        ".5",
        "1.",
        "1e+2",
        "1e-2",
    ]
    for expression in expressions:
        cases.append(expression_case(expression, 1))

    rules = [
        {"operator": "eq", "value": [1, {"x": True}]},
        {"operator": "neq", "value": {"a": 1, "b": [2]}},
        {"operator": "between", "min": -2.5, "max": 2.5},
        {"operator": "contains", "value": "OK"},
        {"operator": "gt", "value": 1},
        {"expression": "value"},
        {"expression": "not value"},
        {"expression": "value == value"},
    ]
    for rule in rules:
        for value in values:
            result = evaluate_acceptance(rule, value)
            cases.append(
                {
                    "kind": "rule",
                    "rule": rule,
                    "value": value,
                    "expected": {"result": result, "canonical": canonical_json(result).decode()},
                }
            )
    fixtures = ROOT / "frontend" / "tests"
    for case in json.loads((fixtures / "field-cases.json").read_text()):
        try:
            validate_field_value(
                case["step"], case["value"], allow_null=case.get("allow_null", False)
            )
            valid = True
        except (KeyError, TypeError, ValueError):
            valid = False
        assert valid is case["valid"], case
        cases.append({"kind": "field", **case, "expected": {"valid": valid}})
    template_cases = json.loads((fixtures / "template-cases.json").read_text())
    for expected_valid, contents in ((True, template_cases["valid"]), (False, template_cases["invalid"])):
        for content in contents:
            try:
                validate_template_content(content)
                valid = True
            except (KeyError, TypeError, ValueError, SyntaxError):
                valid = False
            assert valid is expected_valid, content
            cases.append(
                {"kind": "template", "content": content, "expected": {"valid": valid}}
            )
    return cases


def main() -> int:
    cases = build_cases()
    with tempfile.TemporaryDirectory(prefix="qserve-acceptance-") as directory:
        path = Path(directory) / "cases.json"
        path.write_text(json.dumps(cases, ensure_ascii=True, allow_nan=False))
        completed = subprocess.run(
            ["node", str(ROOT / "frontend" / "tests" / "differential" / "compare.cjs"), str(path)],
            check=False,
        )
        return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
