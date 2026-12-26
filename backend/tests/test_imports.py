import hashlib
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from docx import Document
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.routers.imports as imports_router
import app.services.imports as imports_service
from app.audit import verify_audit_chain
from app.models import Asset, Attachment, AuditEvent, ImportBatch, Role, Site, User, UserRole
from app.services.import_scopes import sync_batch_scopes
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
    username: str = "author",
    **form: str,
):
    return env.client.post(
        "/api/imports",
        data={"kind": kind, "dry_run": str(dry_run).lower(), "mapping": "{}", **form},
        files={"file": (filename, data, "application/octet-stream")},
        headers=env.headers(username),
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
    reconciliation = imported.json()["report"]["reconciliation"]
    assert reconciliation["status"] == "reconciled"
    assert reconciliation["source_rows"] == 1
    assert reconciliation["actual_rows"] == 1
    assert reconciliation["audited_rows"] == 1
    assert reconciliation["expected_root_sha256"] == reconciliation["actual_root_sha256"]
    proof = env.client.get(
        f"/api/imports/{imported.json()['id']}/reconciliation",
        headers=env.headers("author"),
    )
    assert proof.status_code == 200, proof.text
    assert proof.json()["reconciliation"]["status"] == "reconciled"
    exported = env.client.get(
        f"/api/imports/{imported.json()['id']}/reconciliation/export",
        headers=env.headers("author"),
    )
    assert exported.status_code == 200, exported.text
    assert "expected_root_sha256" in exported.text
    audit = env.client.get(
        "/api/audit/page",
        params={
            "site_id": str(env.site.id),
            "domain": "equipment",
            "action": "import.completed",
            "entity_type": "import_batch",
            "entity_id": imported.json()["id"],
        },
        headers=env.headers("approver"),
    )
    assert audit.status_code == 200, audit.text
    assert len(audit.json()["events"]) == 1
    assert audit.json()["events"][0]["site_id"] == str(env.site.id)
    assert audit.json()["events"][0]["domain"] == "equipment"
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
    audit = env.db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "asset.imported",
            AuditEvent.entity_id == str(child.id),
        )
    )
    assert audit is not None
    assert audit.new_value["parent_id"] == str(parent.id)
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


def test_mixed_site_import_is_rejected_without_writes(env: Environment) -> None:
    other_site = Site(code="LYON", name="Lyon")
    env.db.add(other_site)
    env.db.commit()
    data = table_bytes(
        ["site_code", "code", "name", "domain", "asset_type"],
        [
            ["PARIS", "MIXED-PARIS", "Paris", "equipment", "equipment"],
            ["LYON", "MIXED-LYON", "Lyon", "equipment", "equipment"],
        ],
    )
    response = upload(
        env, "mixed.xlsx", data, dry_run=False, username="admin"
    )
    assert response.status_code == 422, response.text
    assert "exactly one site and domain" in str(response.json()["detail"])
    env.db.expire_all()
    assert env.db.scalars(
        select(Asset).where(Asset.code.in_(["MIXED-PARIS", "MIXED-LYON"]))
    ).all() == []


def test_legacy_mixed_scope_batch_requires_every_scope(env: Environment) -> None:
    other_site = Site(code="LYON", name="Lyon")
    env.db.add(other_site)
    env.db.flush()
    scopes = [
        {"site_id": str(env.site.id), "domain": "equipment"},
        {"site_id": str(other_site.id), "domain": "equipment"},
    ]
    batch = ImportBatch(
        original_name="legacy-mixed.xlsx",
        sha256="a" * 64,
        storage_uri="memory://legacy-mixed",
        kind="assets",
        status="completed",
        report={"scopes": scopes},
        created_by=env.users["admin"].id,
    )
    env.db.add(batch)
    env.db.flush()
    sync_batch_scopes(env.db, batch.id, scopes)
    env.db.commit()

    denied = env.client.get(
        f"/api/imports/{batch.id}", headers=env.headers("author")
    )
    assert denied.status_code == 403
    listing = env.client.get("/api/imports/page", headers=env.headers("author"))
    assert listing.status_code == 200, listing.text
    assert str(batch.id) not in {
        item["id"] for item in listing.json()["items"]
    }
    allowed = env.client.get(
        f"/api/imports/{batch.id}", headers=env.headers("admin")
    )
    assert allowed.status_code == 200, allowed.text


def test_reconciliation_rejects_missing_asset_audit(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_record = imports_service.record_audit

    def skip_asset_audit(*args: object, **kwargs: object) -> object:
        if args[1] == "asset.imported":
            return None
        return real_record(*args, **kwargs)

    monkeypatch.setattr(imports_service, "record_audit", skip_asset_audit)
    response = upload(env, "assets.xlsx", workbook_bytes(), dry_run=False)
    assert response.status_code == 422, response.text
    reconciliation = response.json()["detail"]["reconciliation"]
    assert reconciliation["status"] == "discrepancy"
    assert reconciliation["missing_audit_codes"] == ["EQ-100"]
    assert reconciliation["audit_count_matches"] is False
    env.db.expire_all()
    assert env.db.scalar(select(Asset).where(Asset.code == "EQ-100")) is None


def test_reconciliation_discrepancy_rolls_back_asset_changes(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = workbook_bytes()
    real_apply = imports_router.apply_asset_rows

    def tamper_after_apply(*args: object, **kwargs: object) -> object:
        result = real_apply(*args, **kwargs)
        if not args[4]:
            db = args[0]
            assert isinstance(db, Session)
            asset = db.scalar(select(Asset).where(Asset.code == "EQ-100"))
            assert asset is not None
            asset.name = "Tampered after import"
            db.flush()
        return result

    monkeypatch.setattr(imports_router, "apply_asset_rows", tamper_after_apply)
    response = upload(env, "assets.xlsx", data, dry_run=False)
    assert response.status_code == 422, response.text
    reconciliation = response.json()["detail"]["reconciliation"]
    assert reconciliation["status"] == "discrepancy"
    assert "EQ-100" in {
        item["code"] for item in reconciliation["mismatched_codes"]
    }
    env.db.expire_all()
    assert env.db.scalar(select(Asset).where(Asset.code == "EQ-100")) is None
    batch = env.db.scalars(
        select(ImportBatch).order_by(ImportBatch.created_at.desc())
    ).first()
    assert batch is not None
    assert batch.status == "failed"
    assert batch.report["reconciliation"]["status"] == "discrepancy"
    audit = env.client.get(
        "/api/audit/page",
        params={
            "site_id": str(env.site.id),
            "domain": "equipment",
            "action": "import.failed",
        },
        headers=env.headers("approver"),
    )
    assert audit.status_code == 200, audit.text
    assert len(audit.json()["events"]) == 1
    assert audit.json()["events"][0]["domain"] == "equipment"
    valid, _ = verify_audit_chain(env.db)
    assert valid


def test_import_page_applies_scopes_in_sql_before_keyset_limit(
    env: Environment,
) -> None:
    other_site = Site(code="LYON", name="Lyon")
    env.db.add(other_site)
    env.db.flush()
    base = datetime(2026, 1, 1, tzinfo=UTC)
    visible: list[ImportBatch] = []
    hidden: list[ImportBatch] = []
    for index in range(205):
        batch = ImportBatch(
            original_name=f"visible-{index}.xlsx",
            sha256=f"{index:064x}",
            storage_uri=f"memory://visible-{index}",
            kind="assets",
            status="completed",
            report={},
            created_by=env.users["author"].id,
            created_at=base + timedelta(minutes=index),
        )
        env.db.add(batch)
        visible.append(batch)
    for index, (site_id, domain) in enumerate(
        [(env.site.id, "utilities"), (other_site.id, "equipment")]
    ):
        batch = ImportBatch(
            original_name=f"hidden-{index}.xlsx",
            sha256=f"{index + 1000:064x}",
            storage_uri=f"memory://hidden-{index}",
            kind="assets",
            status="completed",
            report={"scopes": [{"site_id": str(site_id), "domain": domain}]},
            created_by=env.users["author"].id,
            created_at=base + timedelta(days=1, minutes=index),
        )
        env.db.add(batch)
        hidden.append(batch)
    env.db.flush()
    for batch in visible:
        sync_batch_scopes(
            env.db,
            batch.id,
            [{"site_id": str(env.site.id), "domain": "equipment"}],
        )
    for batch in hidden:
        sync_batch_scopes(env.db, batch.id, batch.report["scopes"])
    role = Role(name="import-reader", permissions=["import.read"])
    reader = User(
        username="import-reader",
        display_name="Import Reader",
        password_hash=env.users["author"].password_hash,
        language="en",
    )
    env.db.add_all([role, reader])
    env.db.flush()
    env.db.add(
        UserRole(
            user_id=reader.id,
            role_id=role.id,
            site_id=env.site.id,
            domain="equipment",
        )
    )
    env.db.commit()

    ids: list[str] = []
    after: str | None = None
    pages = 0
    while True:
        query = "/api/imports/page?limit=100"
        if after is not None:
            query += f"&after={after}"
        response = env.client.get(query, headers=env.headers(reader.username))
        assert response.status_code == 200, response.text
        payload = response.json()
        ids.extend(item["id"] for item in payload["items"])
        pages += 1
        after = payload["next_after"]
        if after is None:
            break
    assert pages == 3
    assert len(ids) == 205
    assert len(set(ids)) == 205
    assert set(ids) == {str(batch.id) for batch in visible}
    assert not set(ids).intersection(str(batch.id) for batch in hidden)
    invalid = env.client.get(
        "/api/imports/page?after=not-a-cursor", headers=env.headers(reader.username)
    )
    assert invalid.status_code == 422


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
