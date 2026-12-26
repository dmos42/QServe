import ast
import math
import operator
from collections.abc import Callable
from typing import Any, cast

FIELD_TYPES = {"text", "number", "date", "boolean", "photo", "attachment", "table", "list"}
OPERATORS: dict[str, Callable[..., Any]] = {
    "eq": operator.eq,
    "neq": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}
ALLOWED_CALLS: dict[str, Callable[..., Any]] = {"abs": abs, "min": min, "max": max, "round": round}
ALLOWED_BINARY: dict[type[ast.AST], Callable[..., Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
}
ALLOWED_COMPARE: dict[type[ast.AST], Callable[..., Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
}


def numeric(value: Any) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Numeric value required")
    if not math.isfinite(value):
        raise ValueError("Finite numeric value required")
    return cast(float | int, value)


def evaluate_node(node: ast.AST, value: Any) -> Any:
    if isinstance(node, ast.Expression):
        return evaluate_node(node.body, value)
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool)):
        return node.value
    if isinstance(node, ast.Name) and node.id == "value":
        return value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
        operand = evaluate_node(node.operand, value)
        if isinstance(node.op, ast.Not):
            return not operand
        if isinstance(node.op, ast.USub):
            return -numeric(operand)
        return numeric(operand)
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        values = [bool(evaluate_node(item, value)) for item in node.values]
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.BinOp) and type(node.op) in ALLOWED_BINARY:
        left = evaluate_node(node.left, value)
        right = evaluate_node(node.right, value)
        return ALLOWED_BINARY[type(node.op)](numeric(left), numeric(right))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        operation = ALLOWED_COMPARE.get(type(node.ops[0]))
        if operation is None:
            raise ValueError("Unsupported comparison")
        return operation(evaluate_node(node.left, value), evaluate_node(node.comparators[0], value))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ALLOWED_CALLS
    ):
        if node.keywords or len(node.args) > 2:
            raise ValueError("Unsupported function call")
        args = [evaluate_node(item, value) for item in node.args]
        return ALLOWED_CALLS[node.func.id](*args)
    raise ValueError("Unsupported expression")


def validate_expression(expression: str) -> None:
    if len(expression) > 500:
        raise ValueError("Expression too long")
    tree = ast.parse(expression, mode="eval")
    try:
        evaluate_node(tree, 1)
    except (ArithmeticError, TypeError) as exc:
        raise ValueError("Invalid expression") from exc


def evaluate_acceptance(rule: dict[str, Any] | None, raw_value: Any) -> str:
    if rule is None:
        return "not_applicable"
    try:
        if "expression" in rule:
            return (
                "conformant"
                if bool(evaluate_node(ast.parse(rule["expression"], mode="eval"), raw_value))
                else "non_conformant"
            )
        operation = rule.get("operator")
        if not isinstance(operation, str):
            return "error"
        if operation == "between":
            value = numeric(raw_value)
            return (
                "conformant"
                if numeric(rule["min"]) <= value <= numeric(rule["max"])
                else "non_conformant"
            )
        if operation == "contains":
            return "conformant" if str(rule["value"]) in str(raw_value) else "non_conformant"
        function = OPERATORS.get(operation)
        if function is None:
            raise ValueError("Unsupported acceptance operator")
        expected = rule["value"]
        actual = (
            numeric(raw_value)
            if isinstance(expected, (int, float)) and not isinstance(expected, bool)
            else raw_value
        )
        return "conformant" if function(actual, expected) else "non_conformant"
    except (KeyError, TypeError, ValueError, SyntaxError, ZeroDivisionError):
        return "error"


def validate_template_content(content: dict[str, Any]) -> None:
    steps = content.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("At least one step is required")
    keys: set[str] = set()
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Invalid step")
        key = step.get("key")
        if not isinstance(key, str) or not key or key in keys:
            raise ValueError("Step keys must be unique and non-empty")
        keys.add(key)
        if step.get("type") not in FIELD_TYPES:
            raise ValueError("Unsupported field type")
        labels = step.get("labels", {})
        if not labels.get("fr") or not labels.get("en"):
            raise ValueError("French and English labels are required")
        rule = step.get("acceptance")
        if rule and "expression" in rule:
            validate_expression(rule["expression"])
