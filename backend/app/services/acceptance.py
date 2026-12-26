import ast
import io
import math
import operator
import re
import tokenize
from collections.abc import Callable
from typing import Any, cast

from app.services.fields import exact_keys, validate_report_config, validate_step_definition

NUMBER_PATTERN = re.compile(
    r"(?:(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?)|(?:\.\d(?:_?\d)*))(?:[eE][+-]?\d(?:_?\d)*)?"
)
STRING_PATTERN = re.compile(r"(?:\"(?:[^\"\\\r\n]|\\.)*\"|'(?:[^'\\\r\n]|\\.)*')")
NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
OPERATORS: dict[str, Callable[..., Any]] = {
    "eq": operator.eq,
    "neq": operator.ne,
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}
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
    if abs(value) > 9_007_199_254_740_991:
        raise ValueError("Numeric magnitude outside the safe range")
    return cast(float | int, value)


def equivalent(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return bool(left == right)
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(
            equivalent(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            equivalent(left[key], right[key]) for key in left
        )
    return bool(left == right)


def truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, (str, list, dict)):
        return len(value) > 0
    return True


def absolute(value: Any) -> float | int:
    return numeric(abs(numeric(value)))


def minimum(*values: Any) -> float | int:
    if not values:
        raise ValueError("min expects an argument")
    return numeric(min(numeric(value) for value in values))


def maximum(*values: Any) -> float | int:
    if not values:
        raise ValueError("max expects an argument")
    return numeric(max(numeric(value) for value in values))


def rounded(value: Any, digits: Any = None) -> float | int:
    number = numeric(value)
    if digits is not None:
        if isinstance(digits, bool) or not isinstance(digits, (int, float)):
            raise ValueError("Round digits out of range")
        if isinstance(digits, float):
            if not math.isfinite(digits) or not digits.is_integer():
                raise ValueError("Round digits out of range")
            digits = int(digits)
        if abs(digits) > 308:
            raise ValueError("Round digits out of range")
        return numeric(round(number, digits))
    return numeric(round(number))


ALLOWED_CALLS: dict[str, Callable[..., Any]] = {
    "abs": absolute,
    "min": minimum,
    "max": maximum,
    "round": rounded,
}


def normalized_text(value: str) -> str:
    try:
        return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise ValueError("Unpaired Unicode surrogate") from exc


def evaluate_node(node: ast.AST, value: Any) -> Any:
    if isinstance(node, ast.Expression):
        return evaluate_node(node.body, value)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return normalized_text(node.value)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool)):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            numeric(node.value)
        return node.value
    if isinstance(node, ast.Name) and node.id == "value":
        return value
    if isinstance(node, ast.Name) and node.id in {"true", "false"}:
        return node.id == "true"
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
        operand = evaluate_node(node.operand, value)
        if isinstance(node.op, ast.Not):
            return not truthy(operand)
        if isinstance(node.op, ast.USub):
            return -numeric(operand)
        return numeric(operand)
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        if isinstance(node.op, ast.And):
            for item in node.values:
                if not truthy(evaluate_node(item, value)):
                    return False
            return True
        for item in node.values:
            if truthy(evaluate_node(item, value)):
                return True
        return False
    if isinstance(node, ast.BinOp) and type(node.op) in ALLOWED_BINARY:
        left = evaluate_node(node.left, value)
        right = evaluate_node(node.right, value)
        return numeric(ALLOWED_BINARY[type(node.op)](numeric(left), numeric(right)))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        operation = ALLOWED_COMPARE.get(type(node.ops[0]))
        if operation is None:
            raise ValueError("Unsupported comparison")
        left = evaluate_node(node.left, value)
        right = evaluate_node(node.comparators[0], value)
        if isinstance(node.ops[0], ast.Eq):
            return equivalent(left, right)
        if isinstance(node.ops[0], ast.NotEq):
            return not equivalent(left, right)
        return operation(numeric(left), numeric(right))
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


def validate_string_literal(literal: str) -> None:
    if not STRING_PATTERN.fullmatch(literal):
        raise ValueError("Unsupported string literal")
    simple_escapes = set("abfnrtv\\'\"")
    hexadecimal_escapes = {"x": 2, "u": 4, "U": 8}
    index = 1
    end = len(literal) - 1
    while index < end:
        if literal[index] != "\\":
            index += 1
            continue
        index += 1
        if index >= end:
            raise ValueError("Invalid string escape")
        escaped = literal[index]
        if escaped in simple_escapes:
            index += 1
            continue
        if escaped in "01234567":
            start = index
            while (
                index < end
                and index - start < 3
                and literal[index] in "01234567"
            ):
                index += 1
            if int(literal[start:index], 8) > 255:
                raise ValueError("Octal string escape outside the byte range")
            continue
        if escaped in hexadecimal_escapes:
            length = hexadecimal_escapes[escaped]
            digits = literal[index + 1 : index + 1 + length]
            if len(digits) != length or any(
                digit not in "0123456789abcdefABCDEF" for digit in digits
            ):
                raise ValueError("Invalid hexadecimal string escape")
            index += length + 1
            continue
        raise ValueError("Unsupported string escape")


def expression_tree(expression: str) -> ast.Expression:
    if not isinstance(expression, str):
        raise ValueError("Expression must be text")
    if len(expression) > 500:
        raise ValueError("Expression too long")
    if not expression.strip() or "\n" in expression or "\r" in expression:
        raise ValueError("Expression must be a single non-empty line")
    source = expression.strip()
    try:
        tokens = []
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type in {
                tokenize.ENDMARKER,
                tokenize.NEWLINE,
                tokenize.NL,
                tokenize.INDENT,
                tokenize.DEDENT,
            }:
                continue
            if token.type == tokenize.NUMBER and not NUMBER_PATTERN.fullmatch(token.string):
                raise ValueError("Unsupported numeric literal")
            if token.type == tokenize.STRING:
                validate_string_literal(token.string)
            if token.type == tokenize.NAME and not NAME_PATTERN.fullmatch(token.string):
                raise ValueError("Unsupported name")
            if token.type == tokenize.ERRORTOKEN:
                raise ValueError("Unsupported expression token")
            tokens.append(token)
        if len(tokens) > 200:
            raise ValueError("Expression has too many tokens")
        tree = ast.parse(source, mode="eval")
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        raise ValueError("Invalid expression") from exc
    if not isinstance(tree, ast.Expression):
        raise ValueError("Invalid expression")
    return tree


def evaluate_expression(expression: str, value: Any) -> Any:
    return evaluate_node(expression_tree(expression), value)


def validate_expression(expression: str) -> None:
    try:
        evaluate_expression(expression, 1)
    except (ArithmeticError, TypeError, ValueError, SyntaxError, RecursionError) as exc:
        raise ValueError("Invalid expression") from exc


def validate_acceptance_rule(rule: Any) -> None:
    if not isinstance(rule, dict):
        raise ValueError("Acceptance rule must be an object")
    keys = set(rule)
    if "expression" in rule:
        if keys != {"expression"}:
            raise ValueError("Expression acceptance rules contain only expression")
        validate_expression(rule["expression"])
        return
    operation = rule.get("operator")
    if not isinstance(operation, str):
        raise ValueError("Acceptance rule operator is required")
    if operation == "between":
        if keys != {"operator", "min", "max"}:
            raise ValueError("Between acceptance rules require operator, min and max")
        minimum_bound = numeric(rule["min"])
        maximum_bound = numeric(rule["max"])
        if minimum_bound > maximum_bound:
            raise ValueError("Between acceptance bounds must be ordered")
        return
    if operation == "contains":
        if keys != {"operator", "value"} or not isinstance(rule.get("value"), str):
            raise ValueError("Contains acceptance rules require a text value")
        return
    if operation not in OPERATORS:
        raise ValueError("Unsupported acceptance operator")
    if keys != {"operator", "value"}:
        raise ValueError("Acceptance rules require exactly operator and value")
    if operation not in {"eq", "neq"}:
        numeric(rule["value"])


def evaluate_acceptance(rule: dict[str, Any] | None, raw_value: Any) -> str:
    if rule is None:
        return "not_applicable"
    try:
        validate_acceptance_rule(rule)
        if "expression" in rule:
            return (
                "conformant"
                if truthy(evaluate_expression(rule["expression"], raw_value))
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
            expected = rule["value"]
            if not isinstance(raw_value, str) or not isinstance(expected, str):
                raise ValueError("Contains requires text values")
            return "conformant" if expected in raw_value else "non_conformant"
        function = OPERATORS.get(operation)
        if function is None:
            raise ValueError("Unsupported acceptance operator")
        expected = rule["value"]
        if operation in {"eq", "neq"}:
            result = equivalent(raw_value, expected)
            return "conformant" if result == (operation == "eq") else "non_conformant"
        result = function(numeric(raw_value), numeric(expected))
        return "conformant" if result else "non_conformant"
    except (KeyError, ArithmeticError, TypeError, ValueError, SyntaxError, RecursionError):
        return "error"


def validate_template_content(content: dict[str, Any]) -> None:
    validated = exact_keys(
        content, {"steps", "instrument_policy", "execution_order", "report"}, {"steps"}
    )
    steps = validated["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 200:
        raise ValueError("Between 1 and 200 steps are required")
    execution_order = validated.get("execution_order", "free")
    if not isinstance(execution_order, str) or execution_order not in {"free", "sequential"}:
        raise ValueError("Invalid execution order")
    policy = validated.get("instrument_policy", "block")
    if not isinstance(policy, str) or policy not in {"block", "warning"}:
        raise ValueError("Invalid instrument policy")
    if "report" in validated:
        validate_report_config(validated["report"])
    keys: set[str] = set()
    for step in steps:
        validate_step_definition(step)
        key = step["key"]
        if key in keys:
            raise ValueError("Step keys must be unique")
        keys.add(key)
        rule = step.get("acceptance")
        if rule is not None:
            validate_acceptance_rule(rule)
