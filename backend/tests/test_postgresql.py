import hashlib
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import AuditEvent, RateLimitBucket, utcnow
from app.services.rate_limit import atomic_bucket_count, window_start

DATABASE_URL = os.environ.get("QSERVE_TEST_POSTGRESQL_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="QSERVE_TEST_POSTGRESQL_URL is required for PostgreSQL integration tests",
)


@pytest.fixture(scope="module")
def postgresql() -> Iterator[Engine]:
    assert DATABASE_URL is not None
    backend = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["QSERVE_DATABASE_URL"] = DATABASE_URL
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
        cwd=backend,
        env=environment,
        check=True,
        capture_output=True,
    )
    engine = create_engine(DATABASE_URL, pool_size=20, max_overflow=10)
    yield engine
    engine.dispose()


def test_postgresql_migrations_and_immutable_audit(postgresql: Engine) -> None:
    with postgresql.connect() as connection:
        revision = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
        assert revision == "0008_restore_hardening"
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
