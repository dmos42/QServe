import os
import subprocess
import sys
from pathlib import Path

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
    assert revision == "0012_alert_thresholds"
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

    migrate("head")
    revision, protocols, assets, deviations, indexes = schema()
    assert revision == "0012_alert_thresholds"
    assert "prefill_values" in protocols
    assert {"requalification_months", "risk_class", "alert_thresholds"}.issubset(assets)
    assert "due_at" in deviations
    assert "ix_deviations_due_at" in indexes
