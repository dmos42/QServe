import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from app.audit import verify_audit_chain
from app.cli import main
from app.config import get_settings
from app.models import AuthSession, BackupRecord, utcnow
from tests.conftest import Environment


def test_backup_verify_and_retention_cli(
    env: Environment, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    assert main(["backup", "--kind", "backup"]) == 0
    created = json.loads(capsys.readouterr().out)
    item = env.db.get(BackupRecord, UUID(created["id"]))
    assert item is not None
    assert main(["verify", "--id", created["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True
    item.created_at = utcnow() - timedelta(days=3)
    env.db.commit()
    path = Path(item.storage_uri)
    assert main(["prune", "--days", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["pruned"] == 1
    env.db.expire_all()
    item = env.db.get(BackupRecord, UUID(created["id"]))
    assert item is not None
    assert item.status == "pruned"
    assert item.storage_uri is None
    assert not path.exists()
    assert env.db.scalars(select(AuthSession).where(AuthSession.device_id == "cli-backup")).first() is None
    valid, _ = verify_audit_chain(env.db)
    assert valid


def test_evaluate_alerts_cli_uses_audited_service(
    env: Environment,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert main(["evaluate-alerts", "--days", "30"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["requalification"] == 0
    assert result["calibration"] == 0
    assert result["notifications_created"] == 0
    valid, _ = verify_audit_chain(env.db)
    assert valid
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    with pytest.raises(RuntimeError, match="forbidden during maintenance"):
        main(["evaluate-alerts"])
