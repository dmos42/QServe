from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Text, and_, cast, or_, select
from sqlalchemy.orm import Session, joinedload

from app.canonical import canonical_json
from app.dependencies import AuthContext
from app.models import (
    Asset,
    Attachment,
    Deviation,
    DocumentTemplate,
    Protocol,
    ProtocolResult,
    RawDataSet,
    Report,
)
from app.routers.attachments import attachment_payload
from app.routers.protocols import deviation_payload
from app.schemas import asset_payload, protocol_payload, template_payload
from app.security import as_utc
from app.services.execution import result_payload
from app.services.reports import report_payload
from app.services.scopes import permission_scope, requested_scope

SORT_TYPES = [
    ["text", "uuid"],
    ["text", "uuid"],
    ["text", "text", "integer", "uuid"],
    ["text", "datetime", "uuid"],
    ["text", "integer", "uuid"],
    ["text", "integer", "uuid"],
    ["text", "text", "uuid"],
    ["text", "datetime", "uuid"],
]


@dataclass(frozen=True)
class SearchFamily:
    rank: int
    kind: str
    columns: list[Any]
    statement: Any
    keys: Callable[[Any], list[Any]]
    build: Callable[[Any], dict[str, Any]]


def normalized(value: Any, kind: str) -> Any:
    if kind == "datetime":
        return value.isoformat() if isinstance(value, datetime) else str(value)
    if kind == "uuid":
        return str(value)
    if kind == "integer":
        return int(value)
    return str(value)


def decode_cursor(value: str | None) -> tuple[int, list[Any]] | None:
    if not value:
        return None
    try:
        payload = json.loads(value)
        if not isinstance(payload, dict) or set(payload) != {"rank", "keys"}:
            raise ValueError("Invalid search cursor")
        rank = payload["rank"]
        keys = payload["keys"]
        if isinstance(rank, bool) or not isinstance(rank, int) or not 0 <= rank < len(SORT_TYPES):
            raise ValueError("Invalid search cursor rank")
        types = SORT_TYPES[rank]
        if not isinstance(keys, list) or len(keys) != len(types):
            raise ValueError("Invalid search cursor keys")
        parsed: list[Any] = []
        for key, kind in zip(keys, types, strict=True):
            if kind == "integer":
                if isinstance(key, bool) or not isinstance(key, int):
                    raise ValueError("Invalid integer cursor key")
                parsed.append(key)
            else:
                if not isinstance(key, str):
                    raise ValueError("Invalid text cursor key")
                if kind == "uuid":
                    parsed.append(UUID(key))
                elif kind == "datetime":
                    parsed_value = datetime.fromisoformat(key.replace("Z", "+00:00"))
                    if parsed_value.tzinfo is None:
                        raise ValueError("Cursor datetime requires a timezone")
                    parsed.append(as_utc(parsed_value))
                else:
                    parsed.append(key)
        return rank, parsed
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid search cursor") from exc


def encode_cursor(rank: int, keys: list[Any]) -> str:
    types = SORT_TYPES[rank]
    return canonical_json(
        {
            "rank": rank,
            "keys": [normalized(value, kind) for value, kind in zip(keys, types, strict=True)],
        }
    ).decode()


def keyset_filter(columns: list[Any], values: list[Any]) -> Any:
    conditions = []
    for index, column in enumerate(columns):
        previous = [columns[position] == values[position] for position in range(index)]
        conditions.append(and_(*previous, column > values[index]))
    return or_(*conditions)


def raw_record(item: RawDataSet) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "protocol_id": str(item.protocol_id),
        "result_id": str(item.result_id) if item.result_id else None,
        "attachment_id": str(item.attachment_id),
        "format": item.format,
        "unit": item.unit,
        "records_sha256": item.records_sha256,
        "record_count": item.record_count,
        "metadata": item.raw_metadata,
        "created_by": str(item.created_by),
        "created_at": item.created_at.isoformat(),
    }


def result_scope(protocol: Protocol) -> dict[str, Any]:
    return {"site_id": str(protocol.site_id), "domain": protocol.domain}


def search_records(
    db: Session,
    context: AuthContext,
    query: str,
    site_id: UUID | None,
    domain: str | None,
    limit: int,
    after: str | None,
) -> dict[str, Any]:
    if not 1 <= limit <= 200:
        raise ValueError("Invalid search limit")
    cursor = decode_cursor(after)
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"

    def matches(column: Any) -> Any:
        return column.ilike(pattern, escape="\\")

    def json_matches(column: Any) -> Any:
        return matches(cast(column, Text))

    def scoped(permission: str, site_column: Any, domain_column: Any) -> list[Any]:
        return [
            permission_scope(context, permission, site_column, domain_column),
            *requested_scope(site_id, domain, site_column, domain_column),
        ]

    template_filters = [
        permission_scope(
            context,
            "template.read",
            DocumentTemplate.site_id,
            DocumentTemplate.domain,
            allow_shared_global=True,
        )
    ]
    if site_id is not None:
        template_filters.append(
            or_(DocumentTemplate.site_id == site_id, DocumentTemplate.site_id.is_(None))
        )
    if domain is not None:
        template_filters.append(DocumentTemplate.domain == domain)

    families = [
        SearchFamily(
            0,
            "asset",
            [Asset.code, Asset.id],
            select(Asset).where(
                Asset.deleted_at.is_(None),
                or_(
                    matches(Asset.code),
                    matches(Asset.name),
                    json_matches(Asset.attributes),
                ),
                *scoped("asset.read", Asset.site_id, Asset.domain),
            ),
            lambda row: [row.code, row.id],
            lambda row: {
                "type": "asset",
                "id": str(row.id),
                "code": row.code,
                "label": row.name,
                "scope": result_scope(row),
                "record": asset_payload(row),
            },
        ),
        SearchFamily(
            1,
            "protocol",
            [Protocol.code, Protocol.id],
            select(Protocol).where(
                or_(
                    matches(Protocol.code),
                    matches(Protocol.domain),
                    matches(Protocol.status),
                    json_matches(Protocol.content),
                    json_matches(Protocol.prefill_values),
                ),
                *scoped("protocol.read", Protocol.site_id, Protocol.domain),
            ),
            lambda row: [row.code, row.id],
            lambda row: {
                "type": "protocol",
                "id": str(row.id),
                "code": row.code,
                "label": str(row.status),
                "scope": result_scope(row),
                "record": protocol_payload(row),
            },
        ),
        SearchFamily(
            2,
            "result",
            [Protocol.code, ProtocolResult.step_key, ProtocolResult.version, ProtocolResult.id],
            select(ProtocolResult)
            .join(Protocol, ProtocolResult.protocol_id == Protocol.id)
            .options(joinedload(ProtocolResult.protocol))
            .where(
                json_matches(ProtocolResult.value),
                *scoped("protocol.read", Protocol.site_id, Protocol.domain),
            ),
            lambda row: [row.protocol.code, row.step_key, row.version, row.id],
            lambda row: {
                "type": "result",
                "id": str(row.id),
                "code": f"{row.protocol.code}:{row.step_key}:v{row.version}",
                "label": row.acceptance_status,
                "scope": result_scope(row.protocol),
                "record": result_payload(row),
            },
        ),
        SearchFamily(
            3,
            "deviation",
            [Protocol.code, Deviation.created_at, Deviation.id],
            select(Deviation)
            .join(Protocol, Deviation.protocol_id == Protocol.id)
            .options(joinedload(Deviation.protocol))
            .where(
                or_(
                    matches(Deviation.description),
                    matches(Deviation.justification),
                    matches(Deviation.external_reference),
                    json_matches(Deviation.impact),
                ),
                *scoped("protocol.read", Protocol.site_id, Protocol.domain),
            ),
            lambda row: [row.protocol.code, row.created_at, row.id],
            lambda row: {
                "type": "deviation",
                "id": str(row.id),
                "code": str(row.id),
                "label": row.description[:200],
                "scope": result_scope(row.protocol),
                "record": deviation_payload(row),
            },
        ),
        SearchFamily(
            4,
            "template",
            [DocumentTemplate.code, DocumentTemplate.version, DocumentTemplate.id],
            select(DocumentTemplate).where(
                or_(
                    matches(DocumentTemplate.code),
                    matches(DocumentTemplate.domain),
                    json_matches(DocumentTemplate.content),
                ),
                *template_filters,
            ),
            lambda row: [row.code, row.version, row.id],
            lambda row: {
                "type": "template",
                "id": str(row.id),
                "code": f"{row.code}:v{row.version}",
                "label": str(row.status),
                "scope": {
                    "site_id": str(row.site_id) if row.site_id else None,
                    "domain": row.domain,
                },
                "record": template_payload(row),
            },
        ),
        SearchFamily(
            5,
            "report",
            [Protocol.code, Report.version, Report.id],
            select(Report)
            .join(Protocol, Report.protocol_id == Protocol.id)
            .options(joinedload(Report.protocol))
            .where(
                or_(
                    matches(Report.status),
                    matches(Report.language),
                    json_matches(Report.manifest),
                ),
                *scoped("report.read", Protocol.site_id, Protocol.domain),
            ),
            lambda row: [row.protocol.code, row.version, row.id],
            lambda row: {
                "type": "report",
                "id": str(row.id),
                "code": f"{row.protocol.code}:report:v{row.version}",
                "label": row.status,
                "scope": result_scope(row.protocol),
                "record": report_payload(row),
            },
        ),
        SearchFamily(
            6,
            "attachment",
            [Protocol.code, Attachment.original_name, Attachment.id],
            select(Attachment)
            .join(Protocol, Attachment.protocol_id == Protocol.id)
            .options(joinedload(Attachment.protocol))
            .where(
                Attachment.deleted_at.is_(None),
                or_(
                    matches(Attachment.original_name),
                    matches(Attachment.media_type),
                    matches(Attachment.sha256),
                ),
                *scoped("protocol.read", Protocol.site_id, Protocol.domain),
            ),
            lambda row: [row.protocol.code, row.original_name, row.id],
            lambda row: {
                "type": "attachment",
                "id": str(row.id),
                "code": row.original_name,
                "label": row.media_type,
                "scope": result_scope(row.protocol),
                "record": attachment_payload(row),
            },
        ),
        SearchFamily(
            7,
            "raw_data",
            [Protocol.code, RawDataSet.created_at, RawDataSet.id],
            select(RawDataSet)
            .join(Protocol, RawDataSet.protocol_id == Protocol.id)
            .options(joinedload(RawDataSet.protocol))
            .where(
                or_(
                    matches(RawDataSet.format),
                    matches(RawDataSet.unit),
                    matches(RawDataSet.records_sha256),
                    json_matches(RawDataSet.raw_metadata),
                ),
                *scoped("protocol.read", Protocol.site_id, Protocol.domain),
            ),
            lambda row: [row.protocol.code, row.created_at, row.id],
            lambda row: {
                "type": "raw_data",
                "id": str(row.id),
                "code": f"{row.protocol.code}:raw:{row.id}",
                "label": f"{row.format}:{row.record_count}",
                "scope": result_scope(row.protocol),
                "record": raw_record(row),
            },
        ),
    ]
    candidates: list[tuple[int, list[Any], dict[str, Any]]] = []
    after_rank = cursor[0] if cursor else -1
    for family in families:
        if family.rank < after_rank:
            continue
        statement = family.statement
        if cursor is not None and family.rank == after_rank:
            statement = statement.where(keyset_filter(family.columns, cursor[1]))
        rows = db.scalars(statement.order_by(*family.columns).limit(limit + 1)).all()
        for row in rows:
            raw_keys = family.keys(row)
            keys = [
                normalized(value, kind)
                for value, kind in zip(raw_keys, SORT_TYPES[family.rank], strict=True)
            ]
            candidates.append((family.rank, keys, family.build(row)))
    candidates.sort(key=lambda item: (item[0], item[1]))
    has_more = len(candidates) > limit
    page = candidates[:limit]
    next_after = (
        encode_cursor(page[-1][0], page[-1][1]) if has_more and page else None
    )
    return {
        "query": query,
        "count": len(page),
        "has_more": has_more,
        "next_after": next_after,
        "results": [item[2] for item in page],
    }
