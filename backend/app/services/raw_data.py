from __future__ import annotations

import csv
import io
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from defusedxml import ElementTree

MAX_RAW_RECORDS = 100_000
UNIT_ALIASES = {
    "c": "C",
    "°c": "C",
    "celsius": "C",
    "%": "%",
    "%rh": "%RH",
    "rh": "%RH",
    "pa": "Pa",
    "hpa": "hPa",
    "bar": "bar",
    "rpm": "rpm",
    "s": "s",
    "sec": "s",
    "min": "min",
}


def normalize_unit(value: str) -> str:
    candidate = value.strip()
    normalized = UNIT_ALIASES.get(candidate.lower())
    if normalized is None:
        raise ValueError(f"Unsupported unit: {candidate}")
    return normalized


def field_value(record: dict[str, Any], path: str) -> Any:
    if path in record:
        return record[path]
    current: Any = record
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Timestamp is required")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a timezone")
    return parsed.astimezone(UTC)


def parse_value(value: Any) -> float:
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError("Numeric value is required")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Numeric value is required") from exc
    if not math.isfinite(result):
        raise ValueError("Numeric value must be finite")
    return result


def xml_records(data: bytes) -> list[dict[str, Any]]:
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise ValueError("XML DTD and entities are forbidden")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid XML document") from exc
    elements = root.findall(".//record")
    if not elements:
        elements = [root] if root.tag == "record" else list(root)
    records: list[dict[str, Any]] = []
    for element in elements:
        record = dict(element.attrib)
        for child in element:
            record[child.tag] = child.text or ""
        if not record and element.text:
            record["value"] = element.text
        records.append(record)
    return records


def read_records(filename: str, data: bytes, format: str) -> list[dict[str, Any]]:
    suffix = Path(filename).suffix.lower()
    if format == "csv" and suffix == ".csv":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("CSV must be UTF-8") from exc
        return [dict(row) for row in csv.DictReader(io.StringIO(text))]
    if format == "json" and suffix == ".json":
        try:
            value = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON document") from exc
        records = value.get("records") if isinstance(value, dict) else value
        if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
            raise ValueError("JSON records must be a list of objects")
        return records
    if format == "xml" and suffix == ".xml":
        return xml_records(data)
    raise ValueError("Format and filename extension do not match")


def parse_raw_data(
    filename: str,
    data: bytes,
    format: str,
    default_unit: str,
    timestamp_column: str = "timestamp",
    value_column: str = "value",
    unit_column: str = "unit",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    unit = normalize_unit(default_unit)
    source = read_records(filename, data, format)
    if not source:
        raise ValueError("No raw data records found")
    if len(source) > MAX_RAW_RECORDS:
        raise ValueError("Too many raw data records")
    records: list[dict[str, Any]] = []
    previous: datetime | None = None
    for index, row in enumerate(source, start=1):
        try:
            timestamp = parse_timestamp(field_value(row, timestamp_column))
            value = parse_value(field_value(row, value_column))
            raw_unit = field_value(row, unit_column)
            row_unit = (
                normalize_unit(str(raw_unit)) if raw_unit is not None and raw_unit != "" else unit
            )
            if row_unit != unit:
                raise ValueError("Inconsistent unit")
            if previous is not None and timestamp < previous:
                raise ValueError("Timestamps must be non-decreasing")
            previous = timestamp
            records.append(
                {
                    "timestamp": timestamp.isoformat(),
                    "value": value,
                    "unit": unit,
                    "source_row": index,
                }
            )
        except ValueError as exc:
            raise ValueError(f"Invalid raw data row {index}: {exc}") from exc
    metadata = {
        "parser_version": "qserve-raw-1",
        "source_format": format,
        "unit": unit,
        "record_count": len(records),
        "first_timestamp": records[0]["timestamp"],
        "last_timestamp": records[-1]["timestamp"],
        "timestamp_column": timestamp_column,
        "value_column": value_column,
        "unit_column": unit_column,
    }
    return records, metadata
