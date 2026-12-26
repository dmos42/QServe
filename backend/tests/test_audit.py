import pytest
from sqlalchemy import select

from app.audit import verify_audit_chain
from app.models import AuditEvent
from app.routers.admin import spreadsheet_cell
from tests.conftest import Environment


def test_audit_chain_verifies_after_reload(env: Environment) -> None:
    env.client.get("/api/auth/me", headers=env.headers("author"))
    env.db.expire_all()
    valid, count = verify_audit_chain(env.db)
    assert valid
    assert count >= 12


def test_audit_record_is_immutable_through_orm(env: Environment) -> None:
    entry = env.db.scalar(select(AuditEvent).limit(1))
    assert entry is not None
    with pytest.raises(RuntimeError):
        entry.action = "tampered"
        env.db.flush()
    env.db.rollback()


def test_spreadsheet_formula_injection_is_neutralized() -> None:
    assert spreadsheet_cell("=1+1") == "'=1+1"
    assert spreadsheet_cell("+cmd") == "'+cmd"
    assert spreadsheet_cell("normal") == "normal"
