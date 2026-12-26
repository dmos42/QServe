import hashlib
import io
from pathlib import Path
from uuid import UUID

from docx import Document
from openpyxl import Workbook
from sqlalchemy import select

from app.audit import verify_audit_chain
from app.models import Asset, Attachment, ImportBatch
from tests.conftest import Environment, create_running_protocol


def workbook_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["site_code", "code", "name", "domain", "asset_type", "attributes"])
    sheet.append(
        ["PARIS", "EQ-100", "Imported equipment", "equipment", "equipment", '{"critical": true}']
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
