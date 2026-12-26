import hashlib
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier, BrokenBarrierError, Lock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, insert, select, text, update
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, joinedload

import app.routers.workflows as workflow_router
import app.services.notifications as notification_service
import app.services.reports as report_service
import app.services.signatures as signature_service
import app.services.workflow_tasks as workflow_task_service
from app.audit import ZERO_HASH, record_audit
from app.canonical import chain_hash, hash_value
from app.config import get_settings
from app.dependencies import AuthContext
from app.models import (
    Asset,
    AuditChain,
    AuditEvent,
    AuthSession,
    Deviation,
    DeviationStatus,
    DocumentTemplate,
    ImportBatch,
    Notification,
    Protocol,
    ProtocolStatus,
    RateLimitBucket,
    Report,
    Role,
    Signature,
    Site,
    User,
    UserRole,
    WorkflowTask,
    utcnow,
)
from app.routers.imports import import_page
from app.routers.operations import dashboard_data
from app.schemas import TaskComplete
from app.services.audit_log import audit_page
from app.services.import_scopes import sync_batch_scopes
from app.services.rate_limit import atomic_bucket_count, window_start
from app.services.requalification import iter_due_assets
from app.services.search import search_records
from app.services.signing import get_signing_service
from app.services.workflow import change_status

DATABASE_URL = os.environ.get("QSERVE_TEST_POSTGRESQL_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="QSERVE_TEST_POSTGRESQL_URL is required for PostgreSQL integration tests",
)


@pytest.fixture(scope="module")
def postgresql() -> Iterator[Engine]:
    assert DATABASE_URL is not None
    backend = Path(__file__).resolve().parents[1]
    admin_engine = create_engine(DATABASE_URL, isolation_level="AUTOCOMMIT")
    database = f"qserve_{uuid4().hex[:12]}"
    url = make_url(DATABASE_URL).set(database=database)
    engine: Engine | None = None
    created = False
    try:
        with admin_engine.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{database}"'))
        created = True
        environment = os.environ.copy()
        environment["QSERVE_DATABASE_URL"] = url.render_as_string(hide_password=False)
        environment["QSERVE_AUTO_CREATE_TABLES"] = "false"
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
            cwd=backend,
            env=environment,
            capture_output=True,
            text=True,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"Alembic upgrade failed\n{completed.stdout}\n{completed.stderr}"
            )
        engine = create_engine(url, pool_size=20, max_overflow=10)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        if created:
            with admin_engine.connect() as connection:
                connection.execute(text(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)'))
        admin_engine.dispose()


def test_postgresql_migrations_and_immutable_audit(postgresql: Engine) -> None:
    with postgresql.connect() as connection:
        revision = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
        assert revision == "0013_import_reconciliation"
        event_id = connection.execute(
            insert(AuditEvent)
            .values(
                entity_type="postgresql_test",
                entity_id=str(uuid4()),
                action="insert",
                previous_hash="0" * 64,
                hash=hashlib.sha256(uuid4().bytes).hexdigest(),
            )
            .returning(AuditEvent.id)
        ).scalar_one()
        connection.commit()
    with pytest.raises(DBAPIError, match="immutable GxP record"):
        with postgresql.begin() as connection:
            connection.execute(
                update(AuditEvent).where(AuditEvent.id == event_id).values(action="mutation")
            )
    with postgresql.connect() as connection:
        action = connection.scalar(select(AuditEvent.action).where(AuditEvent.id == event_id))
        assert action == "insert"


def test_postgresql_rate_limit_increment_is_atomic(postgresql: Engine) -> None:
    key = hashlib.sha256(uuid4().bytes).hexdigest()
    started = window_start(utcnow(), 60)

    def increment() -> int:
        with Session(postgresql) as session:
            count = atomic_bucket_count(session, key, started)
            assert count is not None
            session.commit()
            return count

    with ThreadPoolExecutor(max_workers=12) as executor:
        counts = list(executor.map(lambda _: increment(), range(32)))
    assert sorted(counts) == list(range(1, 33))
    with Session(postgresql) as session:
        bucket = session.scalar(select(RateLimitBucket).where(RateLimitBucket.key == key))
        assert bucket is not None
        assert bucket.count == 32


class TolerantBarrier:
    def __init__(self, parties: int) -> None:
        self.barrier = Barrier(parties)

    def wait(self) -> None:
        try:
            self.barrier.wait(timeout=1)
        except BrokenBarrierError:
            pass


def ensure_audit_chain(db: Session) -> None:
    if db.get(AuditChain, 1) is None:
        db.add(AuditChain(id=1, last_hash=ZERO_HASH, last_event_id=None))
        db.flush()


def create_identity(db: Session, prefix: str) -> tuple[str, str]:
    ensure_audit_chain(db)
    role = Role(name=f"{prefix}-role", permissions=["*"])
    owner = User(
        username=f"{prefix}-owner",
        display_name="Owner",
        password_hash=uuid4().hex,
        language="en",
    )
    signer = User(
        username=f"{prefix}-signer",
        display_name="Signer",
        password_hash=uuid4().hex,
        language="en",
        email=f"{prefix}@example.internal",
    )
    db.add_all([role, owner, signer])
    db.flush()
    db.add_all(
        [
            UserRole(user_id=owner.id, role_id=role.id),
            UserRole(user_id=signer.id, role_id=role.id),
        ]
    )
    owner_id = str(owner.id)
    signer_id = str(signer.id)
    db.commit()
    return owner_id, signer_id


def auth_context(db: Session, user_id: str) -> AuthContext:
    user = db.scalars(
        select(User)
        .options(joinedload(User.roles).joinedload(UserRole.role))
        .where(User.id == UUID(user_id))
    ).unique().one()
    return AuthContext(user, AuthSession(device_id="postgresql-concurrency"), uuid4().hex)


def create_protocol_record(
    db: Session,
    owner_id: str,
    prefix: str,
    workflow_snapshot: dict | None = None,
) -> tuple[str, str]:
    ensure_audit_chain(db)
    owner = db.get(User, UUID(owner_id))
    assert owner is not None
    site = Site(code=f"{prefix}-site", name="Concurrency site")
    db.add(site)
    db.flush()
    asset = Asset(
        site_id=site.id,
        asset_type="equipment",
        code=f"{prefix}-asset",
        name="Concurrency asset",
        domain="equipment",
        attributes={},
        created_by=owner.id,
    )
    content = {"steps": []}
    template = DocumentTemplate(
        code=f"{prefix}-template",
        version=1,
        domain="equipment",
        site_id=site.id,
        status="effective",
        content=content,
        content_hash=hash_value(content),
        created_by=owner.id,
    )
    db.add_all([asset, template])
    db.flush()
    protocol = Protocol(
        code=f"{prefix}-protocol",
        template_id=template.id,
        template_version=1,
        asset_id=asset.id,
        site_id=site.id,
        domain="equipment",
        status="report_draft",
        content=content,
        content_hash=hash_value(content),
        workflow_snapshot=workflow_snapshot,
        created_by=owner.id,
    )
    db.add(protocol)
    db.flush()
    protocol_id = str(protocol.id)
    template_id = str(template.id)
    db.commit()
    return protocol_id, template_id


def test_postgresql_concurrent_protocol_transition_has_one_winner(
    postgresql: Engine,
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        protocol_id, _ = create_protocol_record(db, owner_id, prefix)
    barrier = Barrier(2)

    def transition() -> object:
        with Session(postgresql) as db:
            protocol = db.get(Protocol, UUID(protocol_id))
            assert protocol is not None
            context = auth_context(db, signer_id)
            barrier.wait(timeout=10)
            try:
                change_status(
                    db,
                    protocol,
                    ProtocolStatus.REPORT_REVIEW,
                    context,
                    "Concurrent review",
                )
                db.commit()
                return "changed"
            except HTTPException as exc:
                db.rollback()
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: transition(), range(2)))
    assert outcomes.count("changed") == 1, outcomes
    assert outcomes.count(409) == 1, outcomes
    with Session(postgresql) as db:
        protocol = db.get(Protocol, UUID(protocol_id))
        assert protocol is not None
        assert protocol.status == ProtocolStatus.REPORT_REVIEW.value
        assert protocol.version == 2


def test_postgresql_concurrent_signatures_form_one_chain(
    postgresql: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        _, template_id = create_protocol_record(db, owner_id, prefix)
    barrier = TolerantBarrier(2)
    signer = get_signing_service()
    monkeypatch.setattr(signature_service, "verify_password", lambda *_: True)

    def synchronized_signer():
        barrier.wait()
        return signer

    monkeypatch.setattr(signature_service, "get_signing_service", synchronized_signer)

    def sign() -> str:
        with Session(postgresql) as db:
            context = auth_context(db, signer_id)
            signature = signature_service.create_signature(
                db,
                "template",
                UUID(template_id),
                "review",
                context,
                "unused",
                "password",
                uuid4().hex,
            )
            db.commit()
            return str(signature.id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: sign(), range(2)))
    with Session(postgresql) as db:
        signatures = list(
            db.scalars(
                select(Signature).where(
                    Signature.entity_type == "template",
                    Signature.entity_id == template_id,
                )
            )
        )
    assert len(signatures) == 2
    initial = [item for item in signatures if item.previous_hash == ZERO_HASH]
    assert len(initial) == 1
    following = next(item for item in signatures if item.id != initial[0].id)
    assert following.previous_hash == initial[0].hash
    for item in signatures:
        assert item.hash == chain_hash(item.previous_hash, item.manifest)


def test_postgresql_concurrent_task_creation_is_idempotent(
    postgresql: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        snapshot = {
            "tasks": [
                {
                    "key": "review",
                    "stage": "in_review",
                    "assignees": [signer_id],
                    "mode": "parallel",
                }
            ]
        }
        protocol_id, _ = create_protocol_record(db, owner_id, prefix, snapshot)
    barrier = TolerantBarrier(2)
    record_audit = workflow_task_service.record_audit

    def synchronized_audit(*args, **kwargs):
        barrier.wait()
        return record_audit(*args, **kwargs)

    monkeypatch.setattr(workflow_task_service, "record_audit", synchronized_audit)

    def create() -> int:
        with Session(postgresql) as db:
            protocol = db.get(Protocol, UUID(protocol_id))
            assert protocol is not None
            created = workflow_task_service.create_tasks_for_stage(
                db, protocol, "in_review", auth_context(db, signer_id)
            )
            db.commit()
            return len(created)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: create(), range(2)))
    with Session(postgresql) as db:
        count = len(
            list(
                db.scalars(
                    select(WorkflowTask).where(WorkflowTask.protocol_id == UUID(protocol_id))
                )
            )
        )
    assert count == 1


def test_postgresql_concurrent_report_versions_are_unique(
    postgresql: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        protocol_id, _ = create_protocol_record(db, owner_id, prefix)
    barrier = TolerantBarrier(2)

    def fake_render(
        db: Session, report: Report, final: bool, include_global_audit: bool
    ):
        assert isinstance(include_global_audit, bool)
        barrier.wait()
        return Path(f"/reports/{report.id}.pdf"), uuid4().hex, None

    monkeypatch.setattr(report_service, "render_report", fake_render)

    def create() -> object:
        try:
            with Session(postgresql) as db:
                protocol = db.get(Protocol, UUID(protocol_id))
                assert protocol is not None
                report = report_service.create_report(
                    db,
                    protocol,
                    "Concurrent report",
                    "en",
                    auth_context(db, signer_id),
                )
                db.commit()
                return report.version
        except IntegrityError:
            return "IntegrityError"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: create(), range(2)))
    assert sorted(outcomes, key=str) == [1, 2]
    with Session(postgresql) as db:
        versions = list(
            db.scalars(select(Report.version).where(Report.protocol_id == UUID(protocol_id)))
        )
    assert sorted(versions) == [1, 2]


def test_postgresql_concurrent_report_finalization_has_one_winner(
    postgresql: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = uuid4().hex[:10]
    barrier = Barrier(2)

    def fake_render(db: Session, report: Report, final: bool, include_global_audit: bool):
        assert isinstance(include_global_audit, bool)
        return Path(f"/reports/{report.id}-final.pdf"), uuid4().hex, None

    monkeypatch.setattr(report_service, "render_report", fake_render)
    monkeypatch.setattr(signature_service, "verify_password", lambda *_: True)
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        protocol_id, _ = create_protocol_record(db, owner_id, prefix)
        protocol = db.get(Protocol, UUID(protocol_id))
        assert protocol is not None
        report = report_service.create_report(
            db,
            protocol,
            "Concurrent finalization",
            "en",
            auth_context(db, owner_id),
        )
        db.commit()
        report_id = str(report.id)

    def finalize() -> object:
        with Session(postgresql) as db:
            report = db.get(Report, UUID(report_id))
            assert report is not None
            context = auth_context(db, signer_id)
            barrier.wait(timeout=10)
            try:
                report_service.approve_and_finalize_report(
                    db, report, context, "unused", None
                )
                db.commit()
                return "approved"
            except HTTPException as exc:
                db.rollback()
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: finalize(), range(2)))
    assert outcomes.count("approved") == 1, outcomes
    assert outcomes.count(409) == 1, outcomes
    with Session(postgresql) as db:
        report = db.get(Report, UUID(report_id))
        assert report is not None
        assert report.status == "approved"
        signatures = list(
            db.scalars(
                select(Signature).where(
                    Signature.entity_type == "report",
                    Signature.entity_id == report_id,
                )
            )
        )
        assert len(signatures) == 1


def test_postgresql_notification_dispatch_has_one_winner(
    postgresql: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        db.execute(
            update(Notification).where(Notification.status == "pending").values(status="sent")
        )
        _, signer_id = create_identity(db, prefix)
        item = Notification(
            user_id=UUID(signer_id),
            kind="concurrency",
            title="Concurrency",
            body="One delivery only",
            dedupe_key=uuid4().hex,
            status="pending",
        )
        db.add(item)
        db.commit()
        item_id = str(item.id)
    barrier = TolerantBarrier(2)
    lock = Lock()
    deliveries = 0

    def synchronized_send(*args) -> None:
        nonlocal deliveries
        with lock:
            deliveries += 1
        barrier.wait()

    monkeypatch.setattr(notification_service, "send_smtp", synchronized_send)

    def dispatch() -> int:
        with Session(postgresql) as db:
            result = notification_service.dispatch_pending(
                db,
                get_settings(),
                auth_context(db, signer_id),
            )
            return int(result["sent"])

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: dispatch(), range(2)))
    assert deliveries == 1
    with Session(postgresql) as db:
        item = db.get(Notification, UUID(item_id))
        assert item is not None
        assert item.status == "sent"


def test_postgresql_concurrent_task_completion_has_one_winner(
    postgresql: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        snapshot = {
            "tasks": [
                {
                    "key": "review",
                    "stage": "in_review",
                    "assignees": [signer_id],
                    "mode": "parallel",
                    "signature_required": False,
                }
            ]
        }
        protocol_id, _ = create_protocol_record(db, owner_id, prefix, snapshot)
        protocol = db.get(Protocol, UUID(protocol_id))
        assert protocol is not None
        created = workflow_task_service.create_tasks_for_stage(
            db, protocol, "in_review", auth_context(db, signer_id)
        )
        db.commit()
        task_id = str(created[0].id)
    barrier = TolerantBarrier(2)
    actionable = workflow_router.assert_task_actionable

    def synchronized_actionable(*args) -> None:
        barrier.wait()
        return actionable(*args)

    monkeypatch.setattr(workflow_router, "assert_task_actionable", synchronized_actionable)

    def complete() -> object:
        try:
            with Session(postgresql) as db:
                workflow_router.complete_task(
                    UUID(task_id),
                    TaskComplete(reason="Review complete"),
                    db,
                    auth_context(db, signer_id),
                    _rate_limit=None,
                )
                db.commit()
                return "completed"
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: complete(), range(2)))
    assert sorted(outcomes, key=str) == [409, "completed"]
    with Session(postgresql) as db:
        task = db.get(WorkflowTask, UUID(task_id))
        assert task is not None
        assert task.status == "completed"
        assert task.version == 2


def test_postgresql_audit_domain_keyset(postgresql: Engine) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, _ = create_identity(db, prefix)
        owner = db.get(User, UUID(owner_id))
        assert owner is not None
        site = Site(code=f"{prefix}-audit", name="Audit site")
        role = Role(name=f"{prefix}-audit-role", permissions=["audit.read"])
        user = User(
            username=f"{prefix}-auditor",
            display_name="Scoped auditor",
            password_hash=uuid4().hex,
            language="en",
        )
        db.add_all([site, role, user])
        db.flush()
        db.add(
            UserRole(
                user_id=user.id,
                role_id=role.id,
                site_id=site.id,
                domain="equipment",
            )
        )
        for index in range(205):
            record_audit(
                db,
                "protocol.status_changed",
                "protocol",
                f"{prefix}-visible-{index:04d}",
                owner.id,
                site_id=site.id,
                domain="equipment",
            )
        for index in range(5):
            record_audit(
                db,
                "protocol.status_changed",
                "protocol",
                f"{prefix}-hidden-{index:04d}",
                owner.id,
                site_id=site.id,
                domain="other",
            )
        db.commit()
        context = auth_context(db, str(user.id))
        ids: list[int] = []
        after: int | None = None
        while True:
            payload = audit_page(
                db,
                context,
                site.id,
                None,
                None,
                None,
                None,
                False,
                after,
                100,
            )
            ids.extend(item["id"] for item in payload["events"])
            if not payload["has_more"]:
                break
            after = int(payload["next_after"])
        assert len(ids) == 205
        assert len(set(ids)) == 205
        assert ids == sorted(ids, reverse=True)


def test_postgresql_import_visibility_requires_every_scope(
    postgresql: Engine,
) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, _ = create_identity(db, prefix)
        owner = db.get(User, UUID(owner_id))
        assert owner is not None
        allowed_site = Site(code=f"{prefix}-allowed", name="Allowed site")
        other_site = Site(code=f"{prefix}-other", name="Other site")
        role = Role(name=f"{prefix}-import-role", permissions=["import.read"])
        user = User(
            username=f"{prefix}-import-reader",
            display_name="Import reader",
            password_hash=uuid4().hex,
            language="en",
        )
        db.add_all([allowed_site, other_site, role, user])
        db.flush()
        db.add(
            UserRole(
                user_id=user.id,
                role_id=role.id,
                site_id=allowed_site.id,
                domain="equipment",
            )
        )
        scope_sets = [
            [{"site_id": str(allowed_site.id), "domain": "equipment"}],
            [
                {"site_id": str(allowed_site.id), "domain": "equipment"},
                {"site_id": str(other_site.id), "domain": "equipment"},
            ],
            [{"site_id": str(allowed_site.id), "domain": "utilities"}],
            [{"site_id": str(allowed_site.id), "domain": None}],
        ]
        batches: list[ImportBatch] = []
        for index, scopes in enumerate(scope_sets):
            batch = ImportBatch(
                original_name=f"{prefix}-{index}.xlsx",
                sha256=f"{index:064x}",
                storage_uri=f"memory://{prefix}-{index}",
                kind="assets",
                status="completed",
                report={"scopes": scopes},
                created_by=owner.id,
            )
            db.add(batch)
            batches.append(batch)
        db.flush()
        for batch, scopes in zip(batches, scope_sets, strict=True):
            sync_batch_scopes(db, batch.id, scopes)
        db.commit()

        payload = import_page(db, auth_context(db, str(user.id)), None, 100)
        assert [item["id"] for item in payload["items"]] == [str(batches[0].id)]


def test_postgresql_search_keyset_and_json_cast(postgresql: Engine) -> None:
    prefix = uuid4().hex[:10]
    needle = f"needle-{prefix}"
    with Session(postgresql) as db:
        owner_id, _ = create_identity(db, prefix)
        owner = db.get(User, UUID(owner_id))
        assert owner is not None
        site = Site(code=f"{prefix}-search", name="Search site")
        db.add(site)
        db.flush()
        db.add_all(
            [
                Asset(
                    site_id=site.id,
                    asset_type="equipment",
                    code=f"{prefix}-{index:04d}",
                    name=needle,
                    domain="equipment",
                    attributes={"needle": needle},
                    created_by=owner.id,
                )
                for index in range(205)
            ]
        )
        db.commit()
        context = auth_context(db, owner_id)
        after = None
        codes: list[str] = []
        pages = 0
        while True:
            payload = search_records(db, context, needle, None, None, 100, after)
            codes.extend(
                item["code"] for item in payload["results"] if item["type"] == "asset"
            )
            pages += 1
            if not payload["has_more"]:
                break
            after = payload["next_after"]
            assert after is not None
        assert pages == 3
        assert len(codes) == 205
        assert len(set(codes)) == 205
        assert codes == sorted(codes)


def test_postgresql_due_asset_keyset_and_thresholds(postgresql: Engine) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, _ = create_identity(db, prefix)
        owner = db.get(User, UUID(owner_id))
        assert owner is not None
        site = Site(code=f"{prefix}-due", name="Due site")
        db.add(site)
        db.flush()
        due = utcnow() + timedelta(days=10)
        expected = [f"{prefix}-due-{index:04d}" for index in range(505)]
        db.add_all(
            [
                Asset(
                    site_id=site.id,
                    asset_type="equipment",
                    code=code,
                    name="Due asset",
                    domain="equipment",
                    qualification_due_at=due,
                    alert_thresholds=[90, 30, 7],
                    attributes={},
                    created_by=owner.id,
                )
                for code in expected
            ]
        )
        db.add(
            Asset(
                site_id=site.id,
                asset_type="equipment",
                code=f"{prefix}-hidden",
                name="Hidden due asset",
                domain="other",
                qualification_due_at=due,
                alert_thresholds=[90, 30, 7],
                attributes={},
                created_by=owner.id,
            )
        )
        db.commit()
        context = auth_context(db, owner_id)
        rows = list(
            iter_due_assets(
                db,
                context,
                site.id,
                "equipment",
                30,
                kinds=("requalification",),
                page_size=500,
            )
        )
        codes = [asset.code for asset, _, _ in rows]
        assert codes == expected
        assert len(set(codes)) == 505
        assert all(asset.alert_thresholds == [90, 30, 7] for asset, _, _ in rows)


def test_postgresql_dashboard_duration_aggregates(postgresql: Engine) -> None:
    prefix = uuid4().hex[:10]
    with Session(postgresql) as db:
        owner_id, signer_id = create_identity(db, prefix)
        protocol_id, _ = create_protocol_record(db, owner_id, prefix)
        now = utcnow()
        db.add(
            WorkflowTask(
                protocol_id=UUID(protocol_id),
                stage="in_review",
                step_key="review",
                position=0,
                assignee_id=UUID(signer_id),
                status="completed",
                mode="parallel",
                delegable=True,
                signature_required=False,
                definition={},
                due_at=now - timedelta(hours=1),
                completed_at=now - timedelta(minutes=30),
                created_by=UUID(owner_id),
                created_at=now - timedelta(hours=2),
                updated_at=now - timedelta(minutes=30),
            )
        )
        db.add(
            Deviation(
                protocol_id=UUID(protocol_id),
                step_key="review",
                description="Approved deviation",
                impact={},
                justification="Approved assessment",
                status=DeviationStatus.APPROVED,
                created_by=UUID(owner_id),
                approved_by=UUID(signer_id),
                approved_at=now - timedelta(hours=1),
                created_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
            )
        )
        db.commit()
        protocol = db.get(Protocol, UUID(protocol_id))
        assert protocol is not None
        payload = dashboard_data(
            db, auth_context(db, owner_id), protocol.site_id, None, 30, 100
        )
        assert payload["task_stages"][0]["average_completion_seconds"] == pytest.approx(5400.0)
        assert payload["deviation_metrics"]["average_closure_seconds"] == pytest.approx(3600.0)
        assert payload["counts"]["closed_deviations"] == 1
