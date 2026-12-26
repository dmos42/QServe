import math
import re
from copy import deepcopy
from datetime import date
from typing import Any

FIELD_TYPES = {"text", "number", "date", "boolean", "photo", "attachment", "table", "list"}
SCALAR_FIELD_TYPES = {"text", "number", "date", "boolean", "list"}
MAX_NUMERIC_MAGNITUDE = 9_007_199_254_740_991
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
ATTACHMENT_MEDIA_TYPES = {
    "image/jpeg",
    "image/png",
    "application/pdf",
    "text/csv",
    "text/plain",
    "application/json",
    "application/xml",
    "text/xml",
    "application/octet-stream",
}
STEP_KEYS = {
    "key",
    "type",
    "labels",
    "acceptance",
    "requires_second_operator",
    "prefill",
    "options",
    "columns",
}
COLUMN_KEYS = {"key", "type", "labels", "options"}
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STEP_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


def exact_keys(value: Any, allowed: set[str], required: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected an object")
    keys = set(value)
    if not keys <= allowed or (required is not None and not required <= keys):
        raise ValueError("Object keys are invalid")
    return value


def valid_unicode(value: str) -> bool:
    try:
        value.encode("utf-16-le", "surrogatepass").decode("utf-16-le")
    except UnicodeDecodeError:
        return False
    return True


def validate_labels(value: Any) -> None:
    labels = exact_keys(value, {"fr", "en"}, {"fr", "en"})
    for language in ("fr", "en"):
        label = labels[language]
        if (
            not isinstance(label, str)
            or not label.strip()
            or len(label) > 500
            or not valid_unicode(label)
        ):
            raise ValueError("French and English labels are required")


def validate_options(value: Any) -> None:
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise ValueError("List options must contain between 1 and 100 entries")
    values: set[str] = set()
    for option in value:
        item = exact_keys(option, {"value", "labels"}, {"value", "labels"})
        option_value = item["value"]
        if (
            not isinstance(option_value, str)
            or not option_value
            or len(option_value) > 200
            or not valid_unicode(option_value)
            or option_value in values
        ):
            raise ValueError("List option values must be unique, non-empty strings")
        values.add(option_value)
        validate_labels(item["labels"])


def validate_columns(value: Any) -> None:
    if not isinstance(value, list) or not 1 <= len(value) <= 50:
        raise ValueError("Table columns must contain between 1 and 50 entries")
    keys: set[str] = set()
    for column in value:
        item = exact_keys(column, COLUMN_KEYS, {"key", "type", "labels"})
        key = item["key"]
        if (
            not isinstance(key, str)
            or not STEP_KEY_PATTERN.fullmatch(key)
            or key in keys
            or item["type"] not in SCALAR_FIELD_TYPES
        ):
            raise ValueError("Invalid table column")
        keys.add(key)
        validate_labels(item["labels"])
        if item["type"] == "list":
            if "options" not in item:
                raise ValueError("List columns require options")
            validate_options(item["options"])
        elif "options" in item:
            raise ValueError("Options are only valid for list fields")


def validate_prefill(value: Any) -> None:
    prefill = exact_keys(value, {"source", "field", "attribute"}, {"source", "field"})
    source = prefill["source"]
    field = prefill["field"]
    if source not in {"asset", "parent", "site"}:
        raise ValueError("Invalid prefill source")
    allowed_fields = {"code", "name"} if source == "site" else {
        "code",
        "name",
        "domain",
        "asset_type",
        "attribute",
    }
    if field not in allowed_fields:
        raise ValueError("Invalid prefill field")
    if field == "attribute":
        attribute = prefill.get("attribute")
        if set(prefill) != {"source", "field", "attribute"} or not isinstance(attribute, str):
            raise ValueError("Attribute prefill requires an attribute name")
        if not attribute or len(attribute) > 100 or not valid_unicode(attribute):
            raise ValueError("Invalid prefill attribute")
    elif set(prefill) != {"source", "field"}:
        raise ValueError("Unexpected prefill keys")


def validate_report_config(value: Any) -> None:
    report = exact_keys(value, {"title", "introduction"}, {"title", "introduction"})
    validate_labels(report["title"])
    validate_labels(report["introduction"])


def validate_step_definition(step: Any, *, column: bool = False) -> None:
    allowed = COLUMN_KEYS if column else STEP_KEYS
    required = {"key", "type", "labels"}
    item = exact_keys(step, allowed, required)
    key = item["key"]
    if not isinstance(key, str) or not STEP_KEY_PATTERN.fullmatch(key):
        raise ValueError("Invalid step key")
    if item["type"] not in (SCALAR_FIELD_TYPES if column else FIELD_TYPES):
        raise ValueError("Unsupported field type")
    validate_labels(item["labels"])
    if item["type"] == "list":
        if "options" not in item:
            raise ValueError("List fields require options")
        validate_options(item["options"])
    elif "options" in item:
        raise ValueError("Options are only valid for list fields")
    if not column and item["type"] == "table":
        if "columns" not in item:
            raise ValueError("Table fields require columns")
        validate_columns(item["columns"])
    elif "columns" in item:
        raise ValueError("Columns are only valid for table fields")
    if not column:
        if "prefill" in item:
            validate_prefill(item["prefill"])
        if not isinstance(item.get("requires_second_operator", False), bool):
            raise ValueError("requires_second_operator must be boolean")


def validate_number(value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Numeric value required")
    if not math.isfinite(value) or abs(value) > MAX_NUMERIC_MAGNITUDE:
        raise ValueError("Numeric value outside the safe range")


def validate_scalar(step: dict[str, Any], value: Any) -> None:
    field_type = step["type"]
    if field_type == "text":
        if not isinstance(value, str) or len(value) > 10_000 or not valid_unicode(value):
            raise ValueError("Text value required")
    elif field_type == "number":
        validate_number(value)
    elif field_type == "date":
        if not isinstance(value, str) or not DATE_PATTERN.fullmatch(value):
            raise ValueError("ISO date required")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Invalid calendar date") from exc
        if parsed.isoformat() != value:
            raise ValueError("Invalid calendar date")
    elif field_type == "boolean":
        if not isinstance(value, bool):
            raise ValueError("Boolean value required")
    elif field_type == "list":
        if not isinstance(value, str):
            raise ValueError("List value must be a string")
        allowed = {option["value"] for option in step["options"]}
        if value not in allowed:
            raise ValueError("List value is not an allowed option")
    else:
        raise ValueError("Unsupported scalar field")


def validate_attachment_metadata(step: dict[str, Any], value: Any) -> None:
    metadata = exact_keys(value, {"name", "media_type", "size"}, {"name", "media_type", "size"})
    name = metadata["name"]
    media_type = metadata["media_type"]
    size = metadata["size"]
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 255
        or not valid_unicode(name)
        or any(ord(character) < 32 for character in name)
    ):
        raise ValueError("Invalid attachment name")
    if not isinstance(media_type, str) or media_type not in ATTACHMENT_MEDIA_TYPES:
        raise ValueError("Unsupported attachment media type")
    if step["type"] == "photo" and media_type not in {"image/jpeg", "image/png"}:
        raise ValueError("Photo must be JPEG or PNG")
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_UPLOAD_BYTES:
        raise ValueError("Invalid attachment size")


def validate_field_value(step: dict[str, Any], value: Any, *, allow_null: bool = False) -> None:
    if value is None:
        if allow_null:
            return
        raise ValueError("A value is required")
    field_type = step["type"]
    if field_type in SCALAR_FIELD_TYPES:
        validate_scalar(step, value)
        return
    if field_type in {"photo", "attachment"}:
        validate_attachment_metadata(step, value)
        return
    if field_type == "table":
        if not isinstance(value, list) or not 1 <= len(value) <= 100:
            raise ValueError("Table value must contain between 1 and 100 rows")
        columns = step["columns"]
        expected = {column["key"] for column in columns}
        for row in value:
            if not isinstance(row, dict) or set(row) != expected:
                raise ValueError("Table row keys do not match the columns")
            for column in columns:
                validate_scalar(column, row[column["key"]])
        return
    raise ValueError("Unsupported field type")


def resolve_prefill(prefill: dict[str, Any], asset: Any, parent: Any, site: Any) -> Any:
    source = {"asset": asset, "parent": parent, "site": site}[prefill["source"]]
    if source is None:
        raise ValueError("Prefill source is not available")
    field = prefill["field"]
    if field == "attribute":
        attributes = source.attributes
        key = prefill["attribute"]
        if not isinstance(attributes, dict) or key not in attributes:
            raise ValueError("Prefill attribute is not available")
        return deepcopy(attributes[key])
    value = getattr(source, field)
    return deepcopy(value)
