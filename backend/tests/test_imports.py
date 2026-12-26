import hashlib
import io
from pathlib import Path
from uuid import UUID

import pytest
from docx import Document
from openpyxl import Workbook
from sqlalchemy import select

from app.audit import verify_audit_chain
from app.models import Asset, Attachment, ImportBatch
from tests.conftest import Environment, create_running_protocol


def workbook_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(
        [
            "site_code",
            "code",
            "name",
            "domain",
            "asset_type",
            "requalification_months",
            "risk_class",
            "alert_thresholds",
            "attributes",
        ]
    )
    sheet.append(
        [
            "PARIS",
            "EQ-100",
            "Imported equipment",
            "equipment",
            "equipment",
            6,
            "critical",
            "90,30,7",
            '{"critical": true}',
        ]
    )
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def upload(
    env: Environment,
    filename: str,
    data: bytes,
    kind: str = "assets",
    dry_run: bool = True,
    **form: str,
):
    return env.client.post(
        "/api/imports",
        data={"kind": kind, "dry_run": str(dry_run).lower(), "mapping": "{}", **form},
        files={"file": (filename, data, "application/octet-stream")},
        headers=env.headers("author"),
    )


def test_excel_dry_run_then_atomic_import(env: Environment) -> None:
    data = workbook_bytes()
    dry = upload(env, "assets.xlsx", data)
    assert dry.status_code == 201, dry.text
    assert dry.json()["status"] == "dry_run"
    assert dry.json()["total_rows"] == 1
    assert env.db.scalar(select(Asset).where(Asset.code == "EQ-100")) is None
    imported = upload(env, "assets.xlsx", data, dry_run=False)
    assert imported.status_code == 201, imported.text
    assert imported.json()["status"] == "completed"
    assert imported.json()["success_count"] == 1
    env.db.expire_all()
    asset = env.db.scalar(select(Asset).where(Asset.code == "EQ-100"))
    assert asset is not None
    assert asset.attributes == {"critical": True}
    assert asset.requalification_months == 6
    assert asset.risk_class == "critical"
    assert asset.alert_thresholds == [90, 30, 7]
    assert imported.json()["sha256"] == hashlib.sha256(data).hexdigest()
    source = env.client.get(
        f"/api/imports/{imported.json()['id']}/source", headers=env.headers("author")
    )
    assert source.status_code == 200
    assert source.content == data
    valid, _ = verify_audit_chain(env.db)
    assert valid


def test_duplicate_and_versioned_update_are_controlled(env: Environment) -> None:
    data = workbook_bytes()
    assert upload(env, "assets.xlsx", data, dry_run=False).status_code == 201
    duplicate = upload(env, "assets.xlsx", data, dry_run=False)
    assert duplicate.status_code == 422
    assert env.db.scalar(select(Asset).where(Asset.code == "EQ-100")).version == 1
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["site_code", "code", "name", "domain", "asset_type", "version", "change_reason"])
    sheet.append(
        [
            "PARIS",
            "EQ-100",
            "Updated equipment",
            "equipment",
            "equipment",
            1,
            "Migration correction",
        ]
    )
    output = io.BytesIO()
    workbook.save(output)
    updated = upload(
        env, "assets-update.xlsx", output.getvalue(), dry_run=False, update_existing="true"
    )
    assert updated.status_code == 201, updated.text
    env.db.expire_all()
    asset = env.db.scalar(select(Asset).where(Asset.code == "EQ-100"))
    assert asset.name == "Updated equipment"
    assert asset.version == 2


def test_word_document_is_inventoried_and_linked(env: Environment) -> None:
    document = Document()
    document.add_paragraph("Qualification protocol migrated from Word")
    output = io.BytesIO()
    document.save(output)
    data = output.getvalue()
    imported = upload(env, "protocol.docx", data, kind="documents", dry_run=False)
    assert imported.status_code == 201, imported.text
    assert imported.json()["report"]["document"]["paragraphs"] == 1
    protocol, _ = create_running_protocol(env)
    linked = env.client.post(
        f"/api/imports/{imported.json()['id']}/link",
        json={"protocol_id": protocol["id"]},
        headers=env.headers("admin"),
    )
    assert linked.status_code == 201, linked.text
    env.db.expire_all()
    attachment = env.db.get(Attachment, UUID(linked.json()["id"]))
    assert attachment is not None
    assert attachment.sha256 == hashlib.sha256(data).hexdigest()
    assert Path(attachment.storage_uri).exists()


def test_import_list_is_limited_to_creator_or_scope(env: Environment) -> None:
    imported = upload(env, "assets.xlsx", workbook_bytes(), dry_run=False)
    assert imported.status_code == 201
    author_list = env.client.get("/api/imports", headers=env.headers("author"))
    assert author_list.status_code == 200
    assert any(item["id"] == imported.json()["id"] for item in author_list.json())
    executor_list = env.client.get("/api/imports", headers=env.headers("executor"))
    assert executor_list.status_code == 403
    batch = env.db.get(ImportBatch, UUID(imported.json()["id"]))
    assert batch is not None
    assert batch.report["scopes"][0]["domain"] == "equipment"


def table_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_import_normalizes_codes_and_builds_parent_hierarchy(env: Environment) -> None:
    data = table_bytes(
        ["site_code", "code", "name", "domain", "asset_type", "parent_code"],
        [
            ["PARIS", "parent-1", "Parent", "equipment", "equipment", None],
            ["PARIS", "child-1", "Child", "equipment", "instrument", "PARENT-1"],
        ],
    )
    imported = upload(env, "hierarchy.xlsx", data, dry_run=False)
    assert imported.status_code == 201, imported.text
    env.db.expire_all()
    parent = env.db.scalar(select(Asset).where(Asset.code == "PARENT-1"))
    child = env.db.scalar(select(Asset).where(Asset.code == "CHILD-1"))
    assert parent is not None and child is not None
    assert child.parent_id == parent.id
    duplicate = upload(
        env,
        "duplicate-case.xlsx",
        table_bytes(
            ["site_code", "code", "name", "domain", "asset_type"],
            [["PARIS", "parent-1", "Duplicate", "equipment", "equipment"]],
        ),
        dry_run=False,
    )
    assert duplicate.status_code == 422
    assert env.db.scalar(select(Asset).where(Asset.code == "PARENT-1")).version == 1


def test_import_rejects_normalized_duplicates_and_parent_cycles(env: Environment) -> None:
    duplicate = upload(
        env,
        "duplicates.xlsx",
        table_bytes(
            ["site_code", "code", "name", "domain", "asset_type"],
            [
                ["PARIS", "eq-case", "First", "equipment", "equipment"],
                ["PARIS", "EQ-CASE", "Second", "equipment", "equipment"],
            ],
        ),
        dry_run=False,
    )
    assert duplicate.status_code == 422
    assert "Duplicate code" in str(duplicate.json()["detail"])
    cycle = upload(
        env,
        "cycle.xlsx",
        table_bytes(
            ["site_code", "code", "name", "domain", "asset_type", "parent_code"],
            [
                ["PARIS", "CYCLE-A", "A", "equipment", "equipment", "CYCLE-B"],
                ["PARIS", "CYCLE-B", "B", "equipment", "equipment", "CYCLE-A"],
            ],
        ),
        dry_run=False,
    )
    assert cycle.status_code == 422
    assert "Parent cycle detected" in str(cycle.json()["detail"])
    assert env.db.scalar(select(Asset).where(Asset.code == "CYCLE-A")) is None


def test_unexpected_import_failure_is_recorded(env: Environment, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_import(*args: object, **kwargs: object) -> None:
        raise RuntimeError("sensitive database detail")

    monkeypatch.setattr("app.routers.imports.apply_asset_rows", fail_import)
    with pytest.raises(RuntimeError, match="Import execution failed"):
        upload(env, "assets.xlsx", workbook_bytes(), dry_run=False)
    env.db.expire_all()
    batch = env.db.scalars(select(ImportBatch).order_by(ImportBatch.created_at.desc())).first()
    assert batch is not None
    assert batch.status == "failed"
    assert batch.error_count == 1
    assert "sensitive database detail" not in str(batch.report)
