import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import sqlalchemy as sa


def test_fresh_sqlite_migration_round_trip(tmp_path: Path) -> None:
    backend = Path(__file__).resolve().parents[1]
    url = f"sqlite:///{tmp_path / 'migration.db'}"
    environment = os.environ.copy()
    environment.update(
        {
            "QSERVE_ENVIRONMENT": "testing",
            "QSERVE_DATABASE_URL": url,
            "QSERVE_STORAGE_PATH": str(tmp_path / "storage"),
            "QSERVE_AUTO_CREATE_TABLES": "false",
            "QSERVE_SIGNING_PRIVATE_KEY": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
        }
    )

    def migrate(target: str) -> None:
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", target]
            if target == "head"
            else [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                "alembic.ini",
                "downgrade",
                target,
            ],
            cwd=backend,
            env=environment,
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def schema() -> tuple[str, set[str], set[str], set[str], set[str]]:
        engine = sa.create_engine(url)
        try:
            with engine.connect() as connection:
                revision = connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).scalar_one()
                inspector = sa.inspect(connection)
                protocol_columns = {
                    column["name"] for column in inspector.get_columns("protocols")
                }
                asset_columns = {column["name"] for column in inspector.get_columns("assets")}
                deviation_columns = {
                    column["name"] for column in inspector.get_columns("deviations")
                }
                deviation_indexes = {
                    index["name"] for index in inspector.get_indexes("deviations")
                }
                return (
                    revision,
                    protocol_columns,
                    asset_columns,
                    deviation_columns,
                    deviation_indexes,
                )
        finally:
            engine.dispose()

    migrate("head")
    revision, protocols, assets, deviations, indexes = schema()
    assert revision == "0013_import_reconciliation"
    assert "prefill_values" in protocols
    assert {"requalification_months", "risk_class", "alert_thresholds"}.issubset(assets)
    assert "due_at" in deviations
    assert "ix_deviations_due_at" in indexes

    migrate("0009_concurrency_hardening")
    revision, protocols, assets, deviations, indexes = schema()
    assert revision == "0009_concurrency_hardening"
    assert "prefill_values" not in protocols
    assert not {"requalification_months", "risk_class", "alert_thresholds"}.intersection(assets)
    assert "due_at" not in deviations
    assert "ix_deviations_due_at" not in indexes

    legacy_batch_id = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
    legacy_site_id = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    legacy_batches = sa.table(
        "import_batches",
        sa.column("id", sa.Uuid),
        sa.column("original_name", sa.String),
        sa.column("sha256", sa.String),
        sa.column("storage_uri", sa.Text),
        sa.column("kind", sa.String),
        sa.column("mapping", sa.JSON),
        sa.column("status", sa.String),
        sa.column("total_rows", sa.Integer),
        sa.column("success_count", sa.Integer),
        sa.column("error_count", sa.Integer),
        sa.column("report", sa.JSON),
        sa.column("created_by", sa.Uuid),
        sa.column("created_at", sa.DateTime),
    )
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(
                legacy_batches.insert().values(
                    id=legacy_batch_id,
                    original_name="legacy.xlsx",
                    sha256="a" * 64,
                    storage_uri="memory://legacy",
                    kind="assets",
                    mapping={},
                    status="completed",
                    total_rows=1,
                    success_count=1,
                    error_count=0,
                    report={
                        "scopes": [
                            {"site_id": str(legacy_site_id), "domain": "equipment"}
                        ]
                    },
                    created_by=UUID("cccccccc-cccc-cccc-cccc-cccccccccccc"),
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
    finally:
        engine.dispose()

    migrate("head")
    revision, protocols, assets, deviations, indexes = schema()
    assert revision == "0013_import_reconciliation"
    assert "prefill_values" in protocols
    assert {"requalification_months", "risk_class", "alert_thresholds"}.issubset(assets)
    assert "due_at" in deviations
    assert "ix_deviations_due_at" in indexes
    legacy_scopes = sa.table(
        "import_batch_scopes",
        sa.column("batch_id", sa.Uuid),
        sa.column("site_id", sa.Uuid),
        sa.column("domain", sa.String),
    )
    engine = sa.create_engine(url)
    try:
        with engine.connect() as connection:
            scope = connection.execute(
                sa.select(legacy_scopes).where(
                    legacy_scopes.c.batch_id == legacy_batch_id
                )
            ).mappings().one()
            assert scope["site_id"] == legacy_site_id
            assert scope["domain"] == "equipment"
    finally:
        engine.dispose()
