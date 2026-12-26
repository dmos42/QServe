import base64
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy.orm import Session

TEST_ROOT = Path(tempfile.mkdtemp(prefix="qserve-tests-"))
os.environ["QSERVE_ENVIRONMENT"] = "testing"
os.environ["QSERVE_DATABASE_URL"] = f"sqlite:///{TEST_ROOT / 'test.db'}"
os.environ["QSERVE_STORAGE_PATH"] = str(TEST_ROOT / "storage")
os.environ["QSERVE_SIGNING_PRIVATE_KEY"] = base64.b64encode(bytes(range(32))).decode()
os.environ["QSERVE_BACKUP_ENCRYPTION_KEY"] = base64.b64encode(bytes(range(32, 64))).decode()
os.environ["QSERVE_AUTO_CREATE_TABLES"] = "true"

from app import security
from app.audit import ZERO_HASH
from app.bootstrap import ROLE_PERMISSIONS
from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import AuditChain, Role, Site, User, UserRole

security.password_hasher = PasswordHash(
    (Argon2Hasher(time_cost=1, memory_cost=1024, parallelism=1),)
)
PASSWORD = "StrongPassword123!"


@dataclass
class Environment:
    client: TestClient
    db: Session
    site: Site
    users: dict[str, User]
    tokens: dict[str, str]

    def login(
        self, username: str, password: str = PASSWORD, device_id: str | None = None
    ) -> dict[str, Any]:
        response = self.client.post(
            "/api/auth/login",
            json={
                "username": username,
                "password": password,
                "device_id": device_id or f"device-{username}-0001",
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        self.tokens[username] = payload["access_token"]
        return payload

    def headers(self, username: str) -> dict[str, str]:
        if username not in self.tokens:
            self.login(username)
        return {"Authorization": f"Bearer {self.tokens[username]}"}


@pytest.fixture(autouse=True)
def reset_database() -> Any:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        db.add(AuditChain(id=1, last_hash=ZERO_HASH, last_event_id=None))
        db.commit()
    yield


@pytest.fixture
def db() -> Any:
    with SessionLocal() as session:
        yield session


@pytest.fixture
def client() -> Any:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def env(client: TestClient, db: Session) -> Environment:
    site = Site(code="PARIS", name="Paris")
    db.add(site)
    roles: dict[str, Role] = {}
    for name, permissions in ROLE_PERMISSIONS.items():
        role = Role(name=name, permissions=permissions)
        db.add(role)
        roles[name] = role
    db.flush()
    users: dict[str, User] = {}
    assignments = {
        "admin": ["admin"],
        "author": ["redacteur"],
        "approver": ["aq"],
        "executor": ["executant"],
        "second": ["executant"],
        "reviewer": ["relecteur"],
        "auditor": ["auditeur"],
    }
    for username, role_names in assignments.items():
        user = User(
            username=username,
            display_name=username.title(),
            password_hash=security.hash_password(PASSWORD),
            language="fr",
        )
        db.add(user)
        db.flush()
        users[username] = user
        for role_name in role_names:
            db.add(
                UserRole(
                    user_id=user.id,
                    role_id=roles[role_name].id,
                    site_id=None if username == "admin" else site.id,
                )
            )
    db.commit()
    environment = Environment(client=client, db=db, site=site, users=users, tokens={})
    for username in assignments:
        environment.login(username)
    return environment


def template_content() -> dict[str, Any]:
    return {
        "instrument_policy": "block",
        "steps": [
            {
                "key": "temperature",
                "type": "number",
                "labels": {"fr": "Température", "en": "Temperature"},
                "acceptance": {"operator": "between", "min": 18, "max": 25},
            },
            {
                "key": "pressure",
                "type": "number",
                "labels": {"fr": "Pression", "en": "Pressure"},
                "acceptance": {"expression": "value >= 1 and value <= 3"},
                "requires_second_operator": True,
            },
            {
                "key": "visual",
                "type": "list",
                "labels": {"fr": "Contrôle visuel", "en": "Visual check"},
                "options": [
                    {"value": "OK", "labels": {"fr": "Conforme", "en": "Conformant"}},
                    {"value": "KO", "labels": {"fr": "Non conforme", "en": "Non-conformant"}},
                ],
                "acceptance": {"operator": "eq", "value": "OK"},
            },
        ],
    }


def create_asset(
    env: Environment,
    code: str = "EQ-001",
    parent_id: UUID | None = None,
    asset_type: str = "equipment",
    calibration_days: int = 365,
) -> dict[str, Any]:
    payload = {
        "site_id": str(env.site.id),
        "parent_id": str(parent_id) if parent_id else None,
        "asset_type": asset_type,
        "code": code,
        "name": code,
        "domain": "equipment",
        "calibration_valid_until": (
            datetime.now(UTC) + timedelta(days=calibration_days)
        ).isoformat(),
        "attributes": {},
    }
    response = env.client.post("/api/assets", json=payload, headers=env.headers("author"))
    assert response.status_code == 201, response.text
    return response.json()


def create_effective_template(
    env: Environment, content: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload = {
        "code": "IQOQ-001",
        "domain": "equipment",
        "site_id": str(env.site.id),
        "content": content if content is not None else template_content(),
    }
    response = env.client.post("/api/templates", json=payload, headers=env.headers("author"))
    assert response.status_code == 201, response.text
    template = response.json()
    response = env.client.post(
        f"/api/templates/{template['id']}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    assert response.status_code == 200, response.text
    response = env.client.post(
        f"/api/templates/{template['id']}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert response.status_code == 200, response.text
    response = env.client.post(
        f"/api/templates/{template['id']}/status",
        json={"target": "effective", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert response.status_code == 200, response.text
    return response.json()


def create_running_protocol(
    env: Environment, content: dict[str, Any] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    asset = create_asset(env)
    create_asset(env, code="INST-001", parent_id=UUID(asset["id"]), asset_type="instrument")
    template = create_effective_template(env, content)
    response = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"], "requalification_months": 12},
        headers=env.headers("author"),
    )
    assert response.status_code == 201, response.text
    protocol = response.json()
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    assert response.status_code == 200, response.text
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert response.status_code == 200, response.text
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_progress"},
        headers=env.headers("executor"),
    )
    assert response.status_code == 200, response.text
    return response.json(), asset
