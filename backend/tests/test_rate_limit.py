import pytest

from app.config import get_settings
from app.models import RateLimitBucket
from tests.conftest import Environment


def test_login_rate_limit_is_persistent_and_hashed(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.db.query(RateLimitBucket).delete()
    env.db.commit()
    monkeypatch.setattr(get_settings(), "rate_limit_login", 2)
    for _ in range(2):
        response = env.client.post(
            "/api/auth/login",
            json={
                "username": "author",
                "password": "WrongPassword123!",
                "device_id": "device-rate-0001",
            },
        )
        assert response.status_code == 401
    limited = env.client.post(
        "/api/auth/login",
        json={
            "username": "author",
            "password": "WrongPassword123!",
            "device_id": "device-rate-0001",
        },
    )
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "60"
    bucket = env.db.query(RateLimitBucket).one()
    assert bucket.count == 3
    assert len(bucket.key) == 64
    assert "testclient" not in bucket.key
