import pytest

from app.db import validate_pool_capacity


def test_postgresql_pool_must_cover_worker_threads() -> None:
    with pytest.raises(RuntimeError, match="capacity 39 must be at least the worker thread limit 40"):
        validate_pool_capacity("postgresql://qserve@db/qserve", 20, 19, 40)
    validate_pool_capacity("postgresql://qserve@db/qserve", 20, 20, 40)


def test_sqlite_does_not_use_server_pool_sizing() -> None:
    validate_pool_capacity("sqlite:///./qserve.db", 1, 0, 40)
