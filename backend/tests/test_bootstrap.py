import pytest
from sqlalchemy import select

from app.bootstrap import bootstrap
from app.config import get_settings
from app.models import User
from tests.conftest import PASSWORD, Environment


def test_bootstrap_uses_configured_username_and_is_idempotent(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "bootstrap_admin_username", "Quality.Admin")
    monkeypatch.setenv("QSERVE_BOOTSTRAP_ADMIN_PASSWORD", PASSWORD)
    bootstrap()
    bootstrap()
    users = env.db.scalars(select(User).where(User.username == "quality.admin")).all()
    assert len(users) == 1
    assert [assignment.role.name for assignment in users[0].roles] == ["admin"]
